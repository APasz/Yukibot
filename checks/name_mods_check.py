from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from threading import Event
from typing import cast
from unittest.mock import AsyncMock, Mock, patch
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx2 import ASGITransport, AsyncClient
from nicegui import ui
from nicegui.elements.button import Button
from nicegui.elements.textarea import Textarea

import config
from _security import Access_Control, Power_Level
from apps import _name_files
from apps._app import App
from apps._config import Mod_Config
from apps._mod import Mod, Mod_Manager
from apps._name_files import build_name_list_archive, load_name_groups, save_name_group, supports_name_groups
from apps._names import NameGroup, NameGroupError, NodeNameGroups, NodeNameGroupUpdate
from apps.sevendays import Mod_7D2D
from checks.mod_page_helpers import native_ui_client, page_context
from checks.storage_helpers import concurrent_edit, during_staging, manager_for, name_group
from node_api.app_state import NodeAppEntry
from node_api.downloads import NodeDownloadStore
from node_api.name_routes import register_name_routes
from node_api.names import NodeNameService
from node_api.request_auth import NodeRequestAuth, NodeRequestContext
from node_api.route_contracts import NodeAuthenticatedRouteService
from node_api.service import NodeApiService
from node_auth import NodeAccessGrant, NodeApiScope, issue_node_token
from web_dash.app_page_names import render_names_editor
from web_dash.names import NameGroupEditorState, format_names, parse_names
from web_dash.nicegui_protocols import _cast_mod_web_route_ui
from web_dash.node_access import LocalNodeAppAccess
from web_dash.service import ModWebService


def _app(directory: Path, scope: str, mod_id: str, *, mod_name: str = "renamed-mod-folder") -> App:
    mod = Mock(spec=Mod)
    mod.name = mod_name
    mod.path = directory / "Mods" / mod.name
    mod.path.mkdir(parents=True)
    mod.native_metadata_id.return_value = mod_id
    manager = Mock(spec=Mod_Manager)
    manager.list_mods.return_value = (mod,)
    app = Mock(spec=App)
    app.name = f"{scope}_test"
    app.scope = scope
    app.directory = directory
    app.mods = manager
    app.update_in_progress = False
    app.config_file_write_level = Power_Level.sudo
    app.lowest_config_file_read_level = Power_Level.user
    return app


def _eko(directory: Path) -> tuple[App, Path]:
    app = _app(directory, "sevendays", "EkoZombieNames_UL")
    path = directory / "Mods/renamed-mod-folder/Config/SupporterNames.txt"
    path.parent.mkdir()
    path.write_bytes(b"\xef\xbb\xbf# Keep this header\r\nAlice\r\n# Middle comment\r\nAlice\r\nSmith, Alex\r\n")
    return app, path


def _first_group(app: App) -> NameGroup:
    groups = load_name_groups(app)
    assert groups and isinstance(groups[0], NameGroup)
    return groups[0]


def _rebirth(directory: Path, *, mod_name: str = "renamed-mod-folder") -> tuple[App, Path]:
    app = _app(directory, "sevendays", "zzz_RebirthModsLight", mod_name=mod_name)
    path = directory / "Mods" / mod_name / "Config/blocks.xml"
    path.parent.mkdir()
    path.write_bytes(
        b'\xef\xbb\xbf<configs>\r\n<!-- Keep formatting and comments -->\r\n<append xpath="/blocks">'
        b'<block name="Other"><property name="RandomNamesGroup1" value="Untouched" /></block>'
        b'<block name="RebirthFeatures"><property class="AdvancedFeatures">'
        b'<property name="UseRandomNames" value="false" />'
        b'<property name="RandomNamesGroup1" value="Alice,Alice" />'
        b"<property name='RandomNamesGroup2' value='Bob &amp; Carol' />"
        b'<property name="RandomNamesGroup3" value="Dave" />'
        b'<property name="RandomNamesGroup4" value="Eve" />'
        b"</property></block></append></configs>\r\n"
    )
    return app, path


@pytest.fixture
def name_downloads(tmp_path: Path) -> Iterator[NodeDownloadStore]:
    with patch.object(config, "DIR_ZIPS", tmp_path / "downloads"):
        downloads = NodeDownloadStore()
        try:
            yield downloads
        finally:
            downloads.close()


def _names_api(
    app: App, service: NodeApiService, auth: NodeAuthenticatedRouteService, downloads: NodeDownloadStore,
) -> FastAPI:
    api = FastAPI()
    register_name_routes(
        api, auth=auth, resolve_app=lambda _name: app, names=service.names, api_prefix="/api/node", downloads=downloads,
    )
    return api


def test_quoted_raw_names_round_trip_and_preserve_occurrences() -> None:
    text = 'Jane, Amy, "Smith, Michael, Alex", Tom, "Harry, Doe", Yuki'
    names = ("Jane", "Amy", "Smith, Michael, Alex", "Tom", "Harry, Doe", "Yuki")
    assert parse_names(text) == names
    assert parse_names('"Harry ""Doc"" Doe",O\'Connor') == ('Harry "Doc" Doe', "O'Connor")
    assert parse_names(format_names((*names, names[2]))) == (*names, names[2])
    state = NameGroupEditorState(name_group("custom", "Custom", names))
    state.add_name("Literal, comma")
    assert parse_names(state.raw_text) == (*names, "Literal, comma")
    for invalid in ('"Incomplete', '"Name"junk,Other', '"Multiple\nlines"'):
        with pytest.raises(ValueError):
            parse_names(invalid)


def test_quoted_names_accept_surrounding_whitespace_without_splitting_literal_commas() -> None:
    assert parse_names('Alice,\t"Smith, Alex" , \tBob\n\t"Harry ""Doc"" Doe"\t') == (
        "Alice", "Smith, Alex", "Bob", 'Harry "Doc" Doe'
    )
    long_name = "雪" * 140_000
    assert parse_names(format_names((long_name,))) == (long_name,)
    for invalid in ('"Alice\n"', '"\rAlice"', '"\n"', '"Alice" "Bob"'):
        with pytest.raises(ValueError):
            parse_names(invalid)


def test_eko_preserves_comments_encoding_duplicates_permissions_and_literal_commas(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    path.chmod(0o640)
    groups = load_name_groups(app)
    assert groups is not None and len(groups) == 1
    group = groups[0]
    assert isinstance(group, NameGroup)
    assert group.names == ("Alice", "Alice", "Smith, Alex")
    assert group.supports_commas and not group.restart_required and group.comment_prefix == "#"
    names = ("雪", 'Harry "Doc" Doe', "Smith, Alex", "雪")
    saved = save_name_group(app, group.group_id, names, expected_revision=group.revision)
    assert saved.names == names
    assert path.read_bytes().startswith(b"\xef\xbb\xbf# Keep this header\r\n")
    assert b"# Middle comment\r\n" in path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o640
    assert load_name_groups(app) == (saved,)
    cleared = save_name_group(app, saved.group_id, (), expected_revision=saved.revision)
    assert cleared.names == ()
    assert b"# Keep this header" in path.read_bytes()
    assert load_name_groups(app) == (cleared,)


@pytest.mark.parametrize("scope", ["minecraft", "sevendays"])
def test_leading_unicode_marker_in_a_name_survives_reload(tmp_path: Path, scope: str) -> None:
    if scope == "minecraft":
        app = _app(tmp_path, scope, "villagernames")
    else:
        app, path = _eko(tmp_path)
        path.write_bytes(b"")
    group = _first_group(app)
    names = ("\ufeff#Alice", "Bob")
    saved = save_name_group(app, group.group_id, names, expected_revision=group.revision)
    assert _first_group(app) == saved
    assert saved.names == names


def test_name_download_contains_only_saved_native_files_under_mod_folders(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    (path.parent.parent / "EkoZombieNames_UL.dll").write_bytes(b"Not a names file")
    original = path.read_bytes()
    with ZipFile(BytesIO(build_name_list_archive(app))) as archive:
        assert archive.namelist() == ["renamed-mod-folder/Config/SupporterNames.txt"]
        assert archive.read(archive.namelist()[0]) == original
    assert path.read_bytes() == original
    group = _first_group(app)
    save_name_group(app, group.group_id, ("New saved name",), expected_revision=group.revision)
    with ZipFile(BytesIO(build_name_list_archive(app))) as archive:
        assert archive.read(archive.namelist()[0]) == path.read_bytes()
        assert b"New saved name" in archive.read(archive.namelist()[0])


def test_name_download_keeps_a_snapshot_without_blocking_saves_during_compression(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    original = path.read_bytes()
    group = _first_group(app)
    write_member = ZipFile.writestr
    with ThreadPoolExecutor(max_workers=1) as executor:
        def save_during_compression(archive: ZipFile, member: str, content: bytes) -> None:
            executor.submit(
                save_name_group, app, group.group_id, ("Changed during download",), expected_revision=group.revision,
            ).result(timeout=2)
            write_member(archive, member, content)

        with patch.object(ZipFile, "writestr", new=save_during_compression):
            content = build_name_list_archive(app)
    with ZipFile(BytesIO(content)) as archive:
        assert archive.read(archive.namelist()[0]) == original
    assert _first_group(app).names == ("Changed during download",)


def test_rebirth_download_includes_its_shared_config_once_for_all_four_pools(tmp_path: Path) -> None:
    app, path = _rebirth(tmp_path)
    with ZipFile(BytesIO(build_name_list_archive(app))) as archive:
        assert archive.namelist() == ["renamed-mod-folder/Config/blocks.xml"]
        assert archive.read(archive.namelist()[0]) == path.read_bytes()


def test_empty_rebirth_pool_is_downloadable_and_repairable(tmp_path: Path) -> None:
    app, path = _rebirth(tmp_path)
    original = path.read_bytes().replace(b"Alice,Alice", b"")
    path.write_bytes(original)
    group = _first_group(app)
    assert not group.names and not group.allow_empty
    with ZipFile(BytesIO(build_name_list_archive(app))) as archive:
        assert archive.read(archive.namelist()[0]) == original
    with pytest.raises(ValueError, match="at least one"):
        save_name_group(app, group.group_id, (), expected_revision=group.revision)
    saved = save_name_group(app, group.group_id, ("Repaired",), expected_revision=group.revision)
    assert _first_group(app) == saved


def test_name_download_includes_all_enabled_naming_mods(tmp_path: Path) -> None:
    app, eko_path = _eko(tmp_path)
    rebirth_app, rebirth_path = _rebirth(tmp_path, mod_name="RebirthLight")
    assert app.mods and rebirth_app.mods
    eko_mod = app.mods.list_mods()[0]
    rebirth_mod = rebirth_app.mods.list_mods()[0]
    cast(Mock, app.mods).list_mods.return_value = (eko_mod, rebirth_mod)
    with ZipFile(BytesIO(build_name_list_archive(app))) as archive:
        assert set(archive.namelist()) == {
            "renamed-mod-folder/Config/SupporterNames.txt", "RebirthLight/Config/blocks.xml",
        }
        assert archive.read("renamed-mod-folder/Config/SupporterNames.txt") == eko_path.read_bytes()
        assert archive.read("RebirthLight/Config/blocks.xml") == rebirth_path.read_bytes()


def test_name_download_rejects_apps_without_client_name_files_and_disabled_mods(tmp_path: Path) -> None:
    minecraft = _app(tmp_path / "minecraft", "minecraft", "villagernames")
    with pytest.raises(FileNotFoundError, match="does not require"):
        build_name_list_archive(minecraft)
    app, _path = _eko(tmp_path / "sevendays")
    cast(Mock, app.mods).list_mods.return_value = ()
    with pytest.raises(FileNotFoundError, match="No enabled naming mods"):
        build_name_list_archive(app)


@pytest.mark.parametrize("contents", [None, b"Invalid\xff", b"Invalid\x00name\n"])
def test_name_download_rejects_missing_or_invalid_files(tmp_path: Path, contents: bytes | None) -> None:
    app, path = _eko(tmp_path)
    if contents is None:
        path.unlink()
    else:
        path.write_bytes(contents)
    with pytest.raises((FileNotFoundError, ValueError)):
        build_name_list_archive(app)


def test_name_files_apply_the_size_limit_to_encoded_content_and_preserved_comments(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    original = path.read_bytes()
    group = _first_group(app)
    with patch.object(_name_files, "MAX_CONFIG_FILE_BYTES", len(original)):
        with pytest.raises(ValueError, match="exceeds"):
            save_name_group(app, group.group_id, ("雪" * 12,), expected_revision=group.revision)
        assert path.read_bytes() == original
        path.write_bytes(original + b"X")
        groups = load_name_groups(app)
        assert groups and isinstance(groups[0], NameGroupError)
        with pytest.raises(ValueError, match="exceeds"):
            build_name_list_archive(app)


def test_non_file_name_source_reports_a_group_error(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    path.unlink()
    path.mkdir()
    groups = load_name_groups(app)
    assert groups and isinstance(groups[0], NameGroupError)
    assert "regular file" in groups[0].load_error
    with pytest.raises(ValueError, match="regular file"):
        build_name_list_archive(app)


def test_name_download_rejects_escaping_symlinks_and_invalid_archive_paths(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("Outside", encoding="utf-8")
    path.unlink()
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="outside"):
        build_name_list_archive(app)
    path.unlink()
    path.write_text("Names", encoding="utf-8")
    assert app.mods
    app.mods.list_mods()[0].name = "../escaped"
    with pytest.raises(ValueError, match="path is invalid"):
        build_name_list_archive(app)


@pytest.mark.parametrize("separator", ["\u2028", "\x85", "\v"])
def test_eko_rejects_control_characters_in_names_instead_of_splitting_them(tmp_path: Path, separator: str) -> None:
    app, path = _eko(tmp_path)
    path.write_text(f"Alice{separator}Bob\n", encoding="utf-8")
    original = path.read_bytes()
    groups = load_name_groups(app)
    assert groups and isinstance(groups[0], NameGroupError)
    group = groups[0]
    with pytest.raises(ValueError):
        save_name_group(app, group.group_id, ("New",), expected_revision="a" * 64)
    assert path.read_bytes() == original


def test_eko_rejects_comment_names_and_stale_saves(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    group = _first_group(app)
    with pytest.raises(ValueError, match="comments"):
        save_name_group(app, group.group_id, ("# Hidden",), expected_revision=group.revision)
    path.write_text("Changed externally\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed on disk"):
        save_name_group(app, group.group_id, ("Alice",), expected_revision=group.revision)
    assert path.read_text() == "Changed externally\n"


@pytest.mark.parametrize("existing", [False, True])
def test_names_keep_external_changes_during_publication(tmp_path: Path, existing: bool) -> None:
    app = _app(tmp_path, "minecraft", "villagernames")
    pointer = tmp_path / "config/villagernames/customnames.txt"
    if existing:
        pointer.parent.mkdir(parents=True)
        pointer.write_text("Original\n")
    group = _first_group(app)
    with concurrent_edit(pointer, b"Other names\n"), pytest.raises(RuntimeError, match="changed on disk"):
        save_name_group(app, group.group_id, ("New",), expected_revision=group.revision)


@pytest.mark.parametrize("existing", [False, True])
def test_names_recheck_symlink_destination_during_publication(tmp_path: Path, existing: bool) -> None:
    app, path = _eko(tmp_path)
    original = path.with_name("original.txt")
    other = path.with_name("other.txt")
    path.rename(original)
    if not existing:
        original.unlink()
    path.symlink_to(original)
    other.write_bytes(b"Other")
    group = _first_group(app)

    def change_link() -> None:
        path.unlink()
        path.symlink_to(other)

    with during_staging(change_link), pytest.raises(RuntimeError, match="changed on disk"):
        save_name_group(app, group.group_id, ("New",), expected_revision=group.revision)
    assert other.read_bytes() == b"Other"
    assert original.exists() is existing
    assert not existing or b"New" not in original.read_bytes()
    assert not list(path.parent.glob(".yukibot-*.tmp"))


@pytest.mark.parametrize("prefix", ["", "serilum/"])
def test_villager_names_updates_only_the_custom_list(tmp_path: Path, prefix: str) -> None:
    app = _app(tmp_path, "minecraft", "villagernames")
    path = tmp_path / f"config/{prefix}villagernames/customnames.txt"
    path.parent.mkdir(parents=True)
    path.write_text("Alice, Alice, Bob\n", encoding="utf-8")
    defaults = tmp_path / "config/collective/entity_names.json"
    defaults.parent.mkdir()
    defaults.write_text('{"female_names":["Unchanged"]}', encoding="utf-8")
    config = tmp_path / "config/villagernames.json5"
    config.write_text('{"useCustomNames":false}', encoding="utf-8")
    group = _first_group(app)
    assert group.restart_required and not group.supports_commas
    saved = save_name_group(
        app, group.group_id, ("Smith, Alex", "Comma,WithoutSpace"), expected_revision=group.revision
    )
    assert saved.names == ("Smith Alex", "Comma WithoutSpace")
    assert path.read_text() == "Smith Alex, Comma WithoutSpace\n"
    assert defaults.read_text() == '{"female_names":["Unchanged"]}'
    assert config.read_text() == '{"useCustomNames":false}'
    with pytest.raises(ValueError, match="line breaks"):
        save_name_group(app, saved.group_id, ("Invalid,\nname",), expected_revision=saved.revision)
    assert save_name_group(app, saved.group_id, (), expected_revision=saved.revision).names == ()


def test_long_names_keep_internal_whitespace_and_normalize_only_around_commas() -> None:
    group = name_group("custom", "Custom", supports_commas=False)
    prefix = "First" + " " * 100_000 + "Middle"
    names = (prefix, "Last")
    assert group.normalize(names) is names
    assert group.normalize((f"{prefix}  ,  Last", "A,,B", ",C,")) == (f"{prefix} Last", "A  B", "C")
    with pytest.raises(ValueError):
        group.normalize((", ,",))


def test_missing_custom_list_can_be_created_but_ambiguous_lists_fail(tmp_path: Path) -> None:
    app = _app(tmp_path, "minecraft", "villagernames")
    group = _first_group(app)
    saved = save_name_group(app, group.group_id, ("Alice",), expected_revision=group.revision)
    assert saved.names == ("Alice",)
    other = tmp_path / "config/serilum/villagernames/customnames.txt"
    other.parent.mkdir(parents=True)
    other.write_text("Other", encoding="utf-8")
    with pytest.raises(ValueError, match="Multiple Villager Names"):
        load_name_groups(app)


def test_rebirth_edits_one_scoped_property_and_preserves_other_group_saves(tmp_path: Path) -> None:
    app, path = _rebirth(tmp_path)
    original = path.read_bytes()
    groups = load_name_groups(app)
    assert groups is not None and len(groups) == 4
    assert all(isinstance(group, NameGroup) and group.restart_required and not group.allow_empty for group in groups)
    assert isinstance(groups[0], NameGroup) and isinstance(groups[1], NameGroup)
    with patch.object(_name_files, "_rebirth_properties", wraps=_name_files._rebirth_properties) as parse:
        saved = save_name_group(
            app, groups[0].group_id, ('Alex & "Doc"', "Alex, Doe"), expected_revision=groups[0].revision,
        )
    parse.assert_called_once()
    assert parse.call_args.args[0] == original
    assert saved.names == ('Alex & "Doc"', "Alex Doe")
    expected = original.replace(b'value="Alice,Alice"', b"value='Alex &amp; \"Doc\",Alex Doe'")
    assert path.read_bytes() == expected
    save_name_group(app, groups[1].group_id, ("New",), expected_revision=groups[1].revision)
    assert _first_group(app).names == saved.names
    assert b'name="UseRandomNames" value="false"' in path.read_bytes()
    ElementTree.fromstring(path.read_bytes())
    before = path.read_bytes()
    with pytest.raises(ValueError, match="at least one"):
        save_name_group(app, saved.group_id, (), expected_revision=saved.revision)
    assert path.read_bytes() == before


@pytest.mark.parametrize("attribute", [b'''note="keep value='Decoy'"''', b'data-value="Decoy"'])
def test_rebirth_saves_only_the_actual_value_attribute(tmp_path: Path, attribute: bytes) -> None:
    app, path = _rebirth(tmp_path)
    original = path.read_bytes().replace(
        b'name="RandomNamesGroup1" value=', b'name="RandomNamesGroup1" ' + attribute + b" value="
    )
    path.write_bytes(original)
    group = _first_group(app)
    saved = save_name_group(app, group.group_id, ("Updated",), expected_revision=group.revision)
    assert path.read_bytes() == original.replace(b'value="Alice,Alice"', b'value="Updated"')
    assert _first_group(app) == saved


def test_rebirth_ignores_unrelated_properties_even_inside_nested_blocks(tmp_path: Path) -> None:
    app, path = _rebirth(tmp_path)
    decoy = b'<property name="RandomNamesGroup1" value="Other" />'
    original = path.read_bytes().replace(
        b'<property name="UseRandomNames"',
        b'<block name="Other">' + decoy + b'</block>'
        b'<property class="Other">' + decoy + b'</property>'
        b'<property name="RandomNamesGroupExtra" />'
        b'<property name="UseRandomNames"',
    ).replace(
        b'</append>',
        b'<property class="AdvancedFeatures"><block name="RebirthFeatures">' + decoy + b'</block></property></append>',
    )
    path.write_bytes(original)
    group = _first_group(app)
    assert group.names == ("Alice", "Alice")
    save_name_group(app, group.group_id, ("New",), expected_revision=group.revision)
    assert path.read_bytes() == original.replace(b"Alice,Alice", b"New")


@pytest.mark.parametrize("property_xml", [
    b'<property name="RandomNamesGroup3" />',
    b'<property name="RandomNamesGroup3" value="Dave"/><property name="RandomNamesGroup3" value="Duplicate"/>',
])
def test_rebirth_ambiguous_property_blocks_only_its_own_edits_and_the_archive(
    tmp_path: Path, property_xml: bytes,
) -> None:
    app, path = _rebirth(tmp_path)
    path.write_bytes(path.read_bytes().replace(b'<property name="RandomNamesGroup3" value="Dave" />', property_xml))
    groups = load_name_groups(app)
    assert groups and isinstance(groups[2], NameGroupError) and isinstance(groups[0], NameGroup)
    with pytest.raises(ValueError, match="RandomNamesGroup3"):
        save_name_group(app, groups[2].group_id, ("Lost",), expected_revision="a" * 64)
    save_name_group(app, groups[0].group_id, ("New",), expected_revision=groups[0].revision)
    assert property_xml in path.read_bytes()
    with pytest.raises(ValueError, match="RandomNamesGroup3"):
        build_name_list_archive(app)


@pytest.mark.parametrize("character", ["\ufffe", "\uffff"])
def test_rebirth_rejects_names_with_characters_forbidden_by_xml(tmp_path: Path, character: str) -> None:
    app, path = _rebirth(tmp_path)
    original = path.read_bytes()
    group = _first_group(app)
    with pytest.raises(ValueError, match="XML"):
        save_name_group(app, group.group_id, (f"Invalid{character}",), expected_revision=group.revision)
    assert path.read_bytes() == original


@pytest.mark.parametrize("contents", [
    b"<broken",
    b'<!DOCTYPE configs [<!ENTITY name "Alice">]><configs/>',
    b'<?xml version="1.0" encoding="ISO-8859-1"?><configs/>',
])
def test_invalid_rebirth_files_are_read_only_errors(tmp_path: Path, contents: bytes) -> None:
    app, path = _rebirth(tmp_path)
    path.write_bytes(contents)
    groups = load_name_groups(app)
    assert groups is not None and all(isinstance(group, NameGroupError) for group in groups)
    assert path.read_bytes() == contents


def test_invalid_rebirth_group_keeps_sibling_groups_editable_but_blocks_the_zip(tmp_path: Path) -> None:
    app, path = _rebirth(tmp_path)
    path.write_bytes(path.read_bytes().replace(b'value="Dave"', b'value="Da&#x2028;ve"'))
    groups = load_name_groups(app)
    assert groups is not None and len(groups) == 4
    assert isinstance(groups[2], NameGroupError) and "line breaks" in groups[2].load_error
    assert isinstance(groups[3], NameGroup)
    saved = save_name_group(app, groups[3].group_id, ("New",), expected_revision=groups[3].revision)
    assert saved.names == ("New",) and b"Da&#x2028;ve" in path.read_bytes()
    with pytest.raises(ValueError, match="line breaks"):
        build_name_list_archive(app)


def test_name_capability_stops_at_first_match(tmp_path: Path) -> None:
    app, _ = _eko(tmp_path)
    manager = cast(Mock, app.mods)
    later = Mock(spec=Mod)
    manager.list_mods.return_value += (later,)

    assert supports_name_groups(app)
    later.native_metadata_id.assert_not_called()


def test_detection_uses_enabled_mod_identity_and_contains_paths(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    mod = Mod_7D2D(Mod_Config(name="renamed-mod-folder", directory=tmp_path / "Mods"))
    (mod.path / "ModInfo.xml").write_text('<xml><Name value="EkoZombieNames_UL" /></xml>', encoding="utf-8")
    cast(Mock, app.mods).list_mods.return_value = (mod,)
    assert supports_name_groups(app)
    cast(Mock, app.mods).list_mods.return_value = ()
    assert not supports_name_groups(app)
    assert load_name_groups(app) is None
    cast(Mock, app.mods).list_mods.return_value = (mod,)
    path.unlink()
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("Unchanged", encoding="utf-8")
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="outside"):
        load_name_groups(app)
    assert outside.read_text() == "Unchanged"


def test_name_contract_round_trips_and_rejects_invalid_transport() -> None:
    group = name_group("eko:custom", "Names", ("Smith, Alex", "雪"), revision="a" * 64)
    payload = group.model_dump(mode="json")
    assert NodeNameGroups.model_validate({"groups": [payload]}).groups == (group,)
    for invalid in (
        {}, {"groups": "bad"}, {"groups": [{}]}, {"groups": [payload, payload]},
        {"groups": [{key: value for key, value in payload.items() if key != "names"}]},
        {"groups": [payload | {"revision": "broken"}]}, {"groups": [payload | {"restart_required": 0}]},
        {"groups": [payload | {"load_error": "failed"}]},
    ):
        with pytest.raises(ValueError):
            NodeNameGroups.model_validate(invalid)
    with pytest.raises(ValueError):
        NodeNameGroupUpdate(names=("Alice",), expected_revision="invalid")
    with pytest.raises(ValueError, match="list or tuple"):
        NodeNameGroupUpdate.model_validate({"names": {"Alice", "Bob"}, "expected_revision": group.revision})
    with pytest.raises(ValueError, match="list or tuple"):
        NodeNameGroups.model_validate({"groups": iter((group,))})


def _name_service(app: App) -> tuple[NodeApiService, Mock]:
    service = NodeApiService()
    service.set_manager(manager_for(app))
    acl = Mock(spec=Access_Control, perm_check=AsyncMock())
    service.set_acl(acl)
    return service, acl


def test_node_rejects_edits_to_replaced_or_busy_instances(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    group = _first_group(app)
    original = path.read_bytes()
    service, _ = _name_service(app)
    manager = service._require_manager()

    def reject_save() -> None:
        with pytest.raises(HTTPException) as error:
            asyncio.run(service.names.save(
                app=app, group_id=group.group_id,
                update=NodeNameGroupUpdate(names=("New",), expected_revision=group.revision), actor_user_id=42,
            ))
        assert error.value.status_code == 409
        assert path.read_bytes() == original
        cast(Mock, app.record_client_pack_name_change).assert_not_called()

    with manager.instance_maintenance(app):
        reject_save()
    manager.apps.clear()
    reject_save()


def test_node_api_checks_permissions_revision_and_invalidates_client_pack(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    service, acl = _name_service(app)
    group = _first_group(app)
    update = NodeNameGroupUpdate(names=("New",), expected_revision=group.revision)
    with patch.object(app, "invalidate_client_pack_content") as invalidate:
        saved = asyncio.run(
            service.names.save(app=app, group_id=group.group_id, update=update, actor_user_id=42)
        )
    acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
    invalidate.assert_called_once_with()
    assert saved.names == ("New",)
    cast(Mock, app.record_client_pack_name_change).assert_called_once_with(saved, previous_revision=group.revision)
    with pytest.raises(HTTPException) as conflict:
        asyncio.run(
            service.names.save(app=app, group_id=group.group_id, update=update, actor_user_id=42)
        )
    assert conflict.value.status_code == 409
    assert cast(Mock, app.record_client_pack_name_change).call_count == 1
    acl.perm_check.side_effect = PermissionError("Denied")
    before = path.read_bytes()
    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            service.names.save(app=app, group_id=group.group_id, update=update, actor_user_id=42)
        )
    assert denied.value.status_code == 403
    assert path.read_bytes() == before
    assert cast(Mock, app.record_client_pack_name_change).call_count == 1


@pytest.mark.parametrize("mod_id", ["EkoZombieNames_UL", "zzz_RebirthModsLight", "villagernames"])
def test_unchanged_names_do_not_rewrite_files_or_invalidate_the_client_pack(tmp_path: Path, mod_id: str) -> None:
    if mod_id == "EkoZombieNames_UL":
        app, path = _eko(tmp_path)
    elif mod_id == "zzz_RebirthModsLight":
        app, path = _rebirth(tmp_path)
    else:
        app = _app(tmp_path, "minecraft", mod_id)
        path = tmp_path / "config/villagernames/customnames.txt"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"Alice, Bob\r\n")
    group = _first_group(app)
    original_bytes = path.read_bytes()
    service, _ = _name_service(app)
    with patch("apps._name_files.atomic_write_bytes") as write:
        saved = asyncio.run(service.names.save(
            app=app,
            group_id=group.group_id,
            update=NodeNameGroupUpdate(names=group.names, expected_revision=group.revision),
            actor_user_id=42,
        ))
    assert saved == group
    write.assert_not_called()
    cast(Mock, app.record_client_pack_name_change).assert_not_called()
    cast(Mock, app.invalidate_client_pack_content).assert_not_called()
    assert path.read_bytes() == original_bytes


def test_normalized_names_that_are_unchanged_do_not_rewrite_the_file(tmp_path: Path) -> None:
    app = _app(tmp_path, "minecraft", "villagernames")
    path = tmp_path / "config/villagernames/customnames.txt"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"Smith Alex\n")
    group = _first_group(app)
    with patch("apps._name_files.atomic_write_bytes") as write:
        assert save_name_group(app, group.group_id, ("Smith, Alex",), expected_revision=group.revision) == group
    write.assert_not_called()


def test_tracking_persistence_failure_still_invalidates_and_audits_the_saved_names(tmp_path: Path) -> None:
    app, path = _eko(tmp_path)
    group = _first_group(app)
    service, _ = _name_service(app)
    cast(Mock, app.record_client_pack_name_change).side_effect = OSError("Disk full")
    with patch("node_api.names.audit_log") as audit:
        saved = asyncio.run(service.names.save(
            app=app, group_id=group.group_id,
            update=NodeNameGroupUpdate(names=("New",), expected_revision=group.revision), actor_user_id=42,
        ))
    assert saved.warning and "client-pack" in saved.warning and "Disk full" not in saved.warning
    assert saved.revision == _first_group(app).revision != group.revision
    assert _first_group(app).names == ("New",)
    assert b"New\r\n" in path.read_bytes()
    cast(Mock, app.invalidate_client_pack_content).assert_called_once_with()
    audit.assert_called_once()


def test_cancelled_save_finishes_writing_invalidating_and_auditing(tmp_path: Path) -> None:
    app, _path = _eko(tmp_path)
    service, _ = _name_service(app)
    group = _first_group(app)
    started, release = Event(), Event()

    def delayed_save(app: App, group_id: str, names: tuple[str, ...], *, expected_revision: str) -> NameGroup:
        started.set()
        if not release.wait(5):
            raise TimeoutError("Save worker was not released.")
        return save_name_group(app, group_id, names, expected_revision=expected_revision)

    async def exercise() -> None:
        task = asyncio.create_task(service.names.save(
            app=app,
            group_id=group.group_id,
            update=NodeNameGroupUpdate(names=("New",), expected_revision=group.revision),
            actor_user_id=42,
        ))
        try:
            async with asyncio.timeout(2):
                while not started.is_set():
                    await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            assert service._client_packs._client_pack_lock(app.name).locked()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task

    with (
        patch("node_api.names.save_name_group", side_effect=delayed_save),
        patch.object(app, "invalidate_client_pack_content") as invalidate,
        patch("node_api.names.audit_log") as audit,
    ):
        asyncio.run(exercise())
    assert _first_group(app).names == ("New",)
    assert not service._client_packs._client_pack_lock(app.name).locked()
    invalidate.assert_called_once_with()
    cast(Mock, app.record_client_pack_name_change).assert_called_once_with(_first_group(app), previous_revision=group.revision)
    audit.assert_called_once_with(
        "names.group_saved", actor_user_id=42, node_name=service.node_name,
        app_name=app.name, group_id=group.group_id, name_count=1,
    )


def test_names_http_routes_use_config_scopes_and_access_levels(tmp_path: Path, name_downloads: NodeDownloadStore) -> None:
    app, path = _eko(tmp_path)
    service, acl = _name_service(app)
    auth = Mock(spec=NodeAuthenticatedRouteService)
    auth.require_access.return_value = NodeRequestContext(grant=None, actor_user_id=42)
    auth.require_actor_level = AsyncMock()
    auth.require_actor.return_value.require_actor_user_id.return_value = 42
    api = _names_api(app, service, auth, name_downloads)

    async def exercise() -> None:
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
            response = await client.get(f"/api/node/apps/{app.name}/names")
            assert response.status_code == 200
            auth.require_access.assert_called_with(
                cast(Request, auth.require_access.call_args.args[0]),
                None,
                app_name=app.name,
                scopes=(NodeApiScope.CONFIGS_READ,),
            )
            auth.require_actor_level.assert_awaited_once_with(auth.require_access.return_value, Power_Level.user)
            groups = NodeNameGroups.model_validate(response.json()).groups
            assert groups
            group = groups[0]
            assert isinstance(group, NameGroup)
            url = f"/api/node/apps/{app.name}/names/{group.group_id}"
            edit = {"names": ["Alice"], "expected_revision": group.revision}
            original = path.read_bytes()
            acl.perm_check.side_effect = PermissionError("Denied")
            assert (await client.put(url, json=edit)).status_code == 403
            assert path.read_bytes() == original
            acl.perm_check.assert_awaited_once_with(42, app.config_file_write_level)
            acl.perm_check.side_effect = None
            response = await client.put(url, json=edit)
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            assert auth.require_access.call_args.kwargs["scopes"] == (NodeApiScope.CONFIGS_WRITE,)
            saved = NameGroup.model_validate(response.json())
            assert saved.names == ("Alice",) and saved.revision != group.revision
            assert (await client.put(url, json=edit)).status_code == 409
            invalid = await client.put(
                f"/api/node/apps/{app.name}/names/{group.group_id}",
                json={"names": [123], "expected_revision": group.revision},
            )
            assert invalid.status_code == 422

            auth.require_actor_level.reset_mock()
            download = await client.get(f"/api/node/apps/{app.name}/names/download")
            assert download.status_code == 200
            assert download.headers["content-type"] == "application/zip"
            assert f"{app.name}-names.zip" in download.headers["content-disposition"]
            assert auth.require_access.call_args.kwargs["scopes"] == (NodeApiScope.MODS_DOWNLOAD,)
            auth.require_actor_level.assert_not_awaited()
            with ZipFile(BytesIO(download.content)) as archive:
                assert archive.read("renamed-mod-folder/Config/SupporterNames.txt") == path.read_bytes()

            save_name_group(app, group.group_id, ("New saved names",), expected_revision=saved.revision)
            resume_headers = {"Range": "bytes=13-", "If-Range": download.headers["etag"]}
            resumed = await client.get(f"/api/node/apps/{app.name}/names/download", headers=resume_headers)
            assert resumed.status_code == 206
            assert resumed.content == download.content[13:]
            fresh = await client.get(f"/api/node/apps/{app.name}/names/download")
            assert fresh.status_code == 200
            assert fresh.headers["etag"] != download.headers["etag"]
            with ZipFile(BytesIO(fresh.content)) as archive:
                assert archive.read("renamed-mod-folder/Config/SupporterNames.txt") == path.read_bytes()

            auth.require_access.side_effect = HTTPException(403, "Mod downloads denied")
            denied = await client.get(f"/api/node/apps/{app.name}/names/download", headers=resume_headers)
            assert denied.status_code == 403

    asyncio.run(exercise())


@pytest.mark.parametrize("scope", [NodeApiScope.MODS_DOWNLOAD, NodeApiScope.MODS_READ, NodeApiScope.CONFIGS_READ])
def test_names_download_verifies_real_token_scopes(
    tmp_path: Path, name_downloads: NodeDownloadStore, scope: NodeApiScope,
) -> None:
    app, _path = _eko(tmp_path)
    secret = "name-download-test-secret"
    auth = NodeRequestAuth(node_name=lambda: "test", http_exception=HTTPException, logger=logging.getLogger(__name__))
    api = _names_api(app, NodeApiService(), auth, name_downloads)
    token = issue_node_token(secret=secret, grant=NodeAccessGrant(
        subject="web:42", node="test", app=app.name, scopes=frozenset({scope}), expires_at=int(time.time()) + 60,
    ))

    async def exercise() -> None:
        async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
            response = await client.get(
                f"/api/node/apps/{app.name}/names/download", headers={"Authorization": f"Bearer {token}"},
            )
            assert response.status_code == (200 if scope is NodeApiScope.MODS_DOWNLOAD else 403)

    with patch.object(config, "MOD_WEB_SERVER", replace(config.MOD_WEB_SERVER, token_secret=secret)):
        asyncio.run(exercise())


def test_editor_preserves_failed_draft_and_uses_actual_saved_names() -> None:
    async def exercise() -> None:
        with native_ui_client() as client:
            group = name_group(
                "villagernames:custom", "Custom names", ("Old",), revision="a" * 64, supports_commas=False
            )
            save = AsyncMock(side_effect=RuntimeError("Conflict"))
            render_names_editor(ui=_cast_mod_web_route_ui(ui), groups=(group,), can_write=True, on_save=save)
            raw = next(element for element in client.elements.values() if isinstance(element, Textarea))
            button = next(
                element
                for element in client.elements.values()
                if isinstance(element, Button) and element.text == "Save group"
            )
            handler = next(
                listener.handler for listener in button._event_listeners.values() if listener.type == "click"
            )
            assert handler is not None
            raw.set_value('"Smith, Alex"')
            with patch.object(ui, "notify"):
                handler(None)
                await asyncio.sleep(0)
            assert raw.value == '"Smith, Alex"' and button.enabled
            save.side_effect = None
            save.return_value = group.model_copy(update={
                "names": ("Smith Alex",), "revision": "b" * 64, "warning": "Check the pack.",
            })
            with patch.object(ui, "notify") as notify:
                handler(None)
                await asyncio.sleep(0)
            assert notify.call_args.kwargs["type"] == "warning" and "Check the pack." in notify.call_args.args[0]
            assert raw.value == "Smith Alex" and not button.enabled
            assert save.call_args.args == (group, ("Smith, Alex",))

    asyncio.run(exercise())


@pytest.mark.parametrize("can_read", [False, True])
def test_local_page_loads_supported_names_only_with_read_access(tmp_path: Path, can_read: bool) -> None:
    app, _path = _eko(tmp_path)
    groups = load_name_groups(app)
    service = ModWebService()
    context = page_context(_cast_mod_web_route_ui(ui))
    entry = NodeAppEntry(
        name=app.name,
        friendly="Test",
        node="test-node",
        scope="sevendays",
        running=False,
        enabled=True,
        supports_mods=False,
        supports_configs=False,
        supports_names=True,
    )
    with (
        patch.object(LocalNodeAppAccess, "entry", new=AsyncMock(return_value=entry)),
        patch.object(LocalNodeAppAccess, "runtime", new=AsyncMock(return_value=None)),
        patch.object(NodeNameService, "groups", new=AsyncMock(return_value=groups)) as load,
        patch.object(service, "_user_has_level", return_value=can_read),
        patch.object(service, "_app_start_blocked_local", return_value=False),
    ):
        data = asyncio.run(service._build_local_app_page_data(app, user=context.user))
    assert data.name_groups == (groups if can_read else ())
    if can_read:
        load.assert_awaited_once_with(app)
    else:
        load.assert_not_awaited()


def test_editor_locks_the_draft_and_prevents_duplicate_saves_while_waiting() -> None:
    async def exercise() -> None:
        with native_ui_client() as client:
            started, release = asyncio.Event(), asyncio.Event()
            calls: list[tuple[str, ...]] = []
            group = name_group("eko:custom", "Names", ("Old",))

            async def save(current: NameGroup, names: tuple[str, ...]) -> NameGroup:
                calls.append(names)
                started.set()
                await release.wait()
                return current.model_copy(update={"names": names})

            render_names_editor(ui=_cast_mod_web_route_ui(ui), groups=(group,), can_write=True, on_save=save)
            raw = next(element for element in client.elements.values() if isinstance(element, Textarea))
            button = next(
                element
                for element in client.elements.values()
                if isinstance(element, Button) and element.text == "Save group"
            )
            handler = next(
                listener.handler for listener in button._event_listeners.values() if listener.type == "click"
            )
            assert handler is not None
            raw.set_value("New")
            handler(None)
            await started.wait()
            assert not raw.enabled and not button.enabled
            handler(None)
            raw.set_value("Arrived while saving")
            with patch.object(ui, "notify"):
                release.set()
                await asyncio.sleep(0)
            assert calls == [("New",)]
            assert raw.value == "New" and not button.enabled

    asyncio.run(exercise())
