from __future__ import annotations

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import stat
from threading import Event, Lock
from unittest.mock import AsyncMock, Mock, patch
import xml.etree.ElementTree as ET

import pytest

from apps._config import AppVersion
from apps._app import App
from apps._updater import AppUpdateState, AppUpdateStatus
from apps.sevendays import SevenDays
from apps.sevendays.platform_config import NativePlatform
from apps.sevendays import profiles
from apps.sevendays.profiles import (
    PROFILE_CATALOG_PATH, PROFILE_MIGRATION_MOD, PROFILE_SAVE_MAPPING_NAME,
    ProfileIdentity, ProfileMigrationExecution, ProfileMigrationRequest, ProfileSelection,
    execute_profile_migration, load_profile_catalog, preview_profile_migration, profile_inventory,
    recover_profile_migrations, sync_profile_migration_mod,
)


STEAM = ProfileIdentity(backend=NativePlatform.STEAM, user_id="76561198000000001")
EOS = ProfileIdentity(backend=NativePlatform.EOS, user_id="00020000000000000000000000000001")
OTHER_STEAM = ProfileIdentity(backend=NativePlatform.STEAM, user_id="76561198000000002")


@pytest.fixture
def environment(tmp_path: Path) -> tuple[Path, Path, tuple[Path, ...]]:
    directory = tmp_path / "server"
    directory.mkdir()
    (directory / "platform.cfg").write_text("platform=Steam\ncrossplatform=EOS\n", encoding="utf-8")
    harmony = directory / "Mods/0_TFP_Harmony"
    harmony.mkdir(parents=True)
    (harmony / "ModInfo.xml").write_text('<xml><Name value="TFP_Harmony"/></xml>')
    for name in ("0Harmony.dll", "TfpHarmony.dll"):
        (harmony / name).write_bytes(b"fixture")
    saves_root = directory / "userdata/Saves"
    saves = tuple(saves_root / "World" / name for name in ("Main", "Secondary"))
    for save in saves:
        player = save / "Player"
        player.mkdir(parents=True)
        (player / f"{EOS.combined}.ttp").write_bytes(b"ttp\x00\x39character inventory and progression")
        (player / f"{EOS.combined}.ttp.bak").write_bytes(b"earlier character")
        (player / f"{EOS.combined}.ttp.meta").write_text(
            f'<PlayerMetaInfo nativeid="{STEAM.combined}" name="Example" level="90" distanceWalked="100"/>',
        )
        (player / EOS.combined).mkdir()
        (player / EOS.combined / "map-tile.png").write_bytes(b"explored map data")
        (save / "players.xml").write_text(
            f'<persistentplayerdata><player platform="EOS" userid="{EOS.user_id}" playername="Example" '
            f'nativeplatform="Steam" nativeuserid="{STEAM.user_id}" playgroup="Steam" '
            f'lastlogin="2026-12-01 00:00:00" position="1,2,3">'
            f'<acl platform="EOS" userid="{EOS.user_id}"/><lpblock pos="1,2,3"/><bedroll pos="3,2,1"/>'
            '</player></persistentplayerdata>', encoding="utf-8",
        )
    (saves_root / "serveradmin.xml").write_text(
        f'<adminTools><admins><user platform="EOS" userid="{EOS.user_id}" permission_level="0"/></admins>'
        f'<blacklist><user platform="EOS" userid="{EOS.user_id}" reason="example"/></blacklist></adminTools>',
    )
    return directory, saves_root, saves


@pytest.fixture
def external_environment(environment, tmp_path: Path) -> tuple[Path, Path, tuple[Path, ...]]:
    directory, saves_root, saves = environment
    external = tmp_path / "external-saves"
    shutil.move(saves_root, external)
    return directory, external, tuple(external / save.relative_to(saves_root) for save in saves)


def inventory(environment: tuple[Path, Path, tuple[Path, ...]], *, version: str = "3.5") -> profiles.ProfileInventory:
    directory, saves_root, saves = environment
    return profile_inventory(
        directory, saves_root, saves, active_save=saves[0], version=AppVersion(main=version), branch_id=None,
    )


def request_for(
    environment: tuple[Path, Path, tuple[Path, ...]], *, reverse: bool = False, replace: bool = False,
    all_saves: bool = True,
) -> ProfileMigrationRequest:
    current = inventory(environment)
    backend = NativePlatform.EOS if reverse else NativePlatform.STEAM
    return ProfileMigrationRequest(
        target_backend=backend,
        profiles=tuple(
            ProfileSelection(
                save_id=profile.save_id, source=profile.identity,
                target=EOS if reverse else STEAM, replace_existing=replace,
            )
            for profile in current.profiles
            if profile.identity.backend is not backend and (all_saves or profile.save_id == "World/Main")
        ),
    )


def migrate(
    environment: tuple[Path, Path, tuple[Path, ...]], request: ProfileMigrationRequest,
) -> profiles.ProfileMigrationResult:
    directory, saves_root, _saves = environment
    current = inventory(environment)
    preview = preview_profile_migration(directory, saves_root, current, request)
    return execute_profile_migration(
        directory, saves_root, current, ProfileMigrationExecution(migration=request, revision=preview.revision),
    )


def test_migration_preserves_characters_maps_claims_permissions_and_reversible_identity_history(environment) -> None:
    directory, saves_root, saves = environment
    current = inventory(environment)
    assert [save.active for save in current.saves] == [True, False]
    assert all(profile.suggested_target == STEAM for profile in current.profiles)
    result = migrate(environment, request_for(environment))
    assert result.profile_count == 2 and result.save_count == 2 and result.backend_changed
    assert Path(result.backup_path, "manifest.json").is_file()
    for save in saves:
        assert not (save / "Player" / f"{EOS.combined}.ttp").exists()
        assert (save / "Player" / f"{STEAM.combined}.ttp").read_bytes() == b"ttp\x00\x39character inventory and progression"
        assert (save / "Player" / STEAM.combined / "map-tile.png").read_bytes() == b"explored map data"
        assert (save / PROFILE_SAVE_MAPPING_NAME).is_file()
        root = ET.parse(save / "players.xml").getroot()
        player = root.find("player")
        assert player is not None and player.get("platform") == "Steam" and player.get("userid") == STEAM.user_id
        assert player.get("nativeuserid") == STEAM.user_id
        assert player.find("lpblock").get("pos") == "1,2,3"
        assert player.find("bedroll").get("pos") == "3,2,1"
        assert player.find("acl").get("userid") == STEAM.user_id
    assert "crossplatform=NONE" in (directory / "platform.cfg").read_text()
    admin = ET.parse(saves_root / "serveradmin.xml").getroot()
    assert all(node.get("userid") == STEAM.user_id for node in admin.iter("user"))
    runtime = directory / PROFILE_MIGRATION_MOD.relative_directory
    assert (runtime / "Yukibot.Profiles.dll").read_bytes().startswith(b"MZ")
    assert ET.parse(runtime / "Profiles.xml").getroot().find("save/identity").get("active") == STEAM.combined
    assert all(profile.suggested_target == EOS for profile in inventory(environment).profiles)
    migrate(environment, request_for(environment, reverse=True))
    for save in saves:
        assert (save / "Player" / f"{EOS.combined}.ttp").is_file()
        assert not (save / "Player" / f"{STEAM.combined}.ttp").exists()
    assert all(pair.active_backend is NativePlatform.EOS for save in load_profile_catalog(saves_root).saves for pair in save.identities)
    assert "crossplatform=EOS" in (directory / "platform.cfg").read_text()


def test_rewritten_files_retain_restrictive_permissions(environment) -> None:
    directory, saves_root, saves = environment
    originals = {directory / "platform.cfg": 0o600, saves_root / "serveradmin.xml": 0o640, saves[0] / "players.xml": 0o600}
    for pointer, mode in originals.items():
        pointer.chmod(mode)
    migrate(environment, request_for(environment))
    assert {pointer: stat.S_IMODE(pointer.stat().st_mode) for pointer in originals} == originals


def test_large_profiles_do_not_need_a_second_staged_copy(environment, monkeypatch) -> None:
    directory, _saves_root, saves = environment
    character = b"ttp\0" + b"x" * 100_000
    for save in saves:
        (save / "Player" / f"{EOS.combined}.ttp").write_bytes(character)

    def limited_space(path: Path, size: int) -> None:
        assert path == directory
        if size > 600_000:
            raise profiles.InsufficientDiskSpaceError("Only room for backup and destination profiles")

    monkeypatch.setattr(profiles, "require_free_disk_space", limited_space)
    migrate(environment, request_for(environment))
    assert all((save / "Player" / f"{STEAM.combined}.ttp").read_bytes() == character for save in saves)


def test_inventory_and_preview_scan_each_player_directory_once(environment, monkeypatch) -> None:
    directory, saves_root, saves = environment
    for number in range(128):
        (saves[0] / "Player" / f"EOS_{number:032x}.ttp").write_bytes(b"ttp\0character")
    request = ProfileMigrationRequest(target_backend=NativePlatform.STEAM, profiles=tuple(
        ProfileSelection(save_id=save.relative_to(saves_root).as_posix(), source=EOS, target=STEAM) for save in saves
    ))
    player_directories = {save / "Player" for save in saves}
    scans: list[Path] = []
    original_iterdir = Path.iterdir

    def counted_iterdir(path: Path) -> Iterator[Path]:
        if path in player_directories:
            scans.append(path)
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", counted_iterdir)
    current = inventory(environment)
    assert len(current.profiles) == 130
    assert sorted(scans) == sorted(player_directories)
    scans.clear()
    assert preview_profile_migration(directory, saves_root, current, request).ready
    assert sorted(scans) == sorted(player_directories)


def test_large_player_and_admin_record_sets_are_indexed_once(environment) -> None:
    directory, saves_root, saves = environment
    records = ET.Element("persistentplayerdata")
    admins = ET.Element("adminTools")
    users = ET.SubElement(admins, "admins")
    selections: list[ProfileSelection] = []
    for number in range(128):
        source = ProfileIdentity(backend=NativePlatform.EOS, user_id=f"{number:032x}")
        target = ProfileIdentity(backend=NativePlatform.STEAM, user_id=str(76561198000000100 + number))
        (saves[0] / "Player" / f"{source.combined}.ttp").write_bytes(b"ttp\0character")
        ET.SubElement(records, "player", platform=source.backend.value, userid=source.user_id)
        ET.SubElement(users, "user", platform=source.backend.value, userid=source.user_id, permission_level="1000")
        selections.append(ProfileSelection(save_id="World/Main", source=source, target=target))
    (saves[0] / "players.xml").write_bytes(ET.tostring(records))
    (saves_root / "serveradmin.xml").write_bytes(ET.tostring(admins))
    request = ProfileMigrationRequest(target_backend=NativePlatform.STEAM, profiles=tuple(selections))
    current = inventory(environment)
    with patch.object(profiles, "_xml_identity", wraps=profiles._xml_identity) as parse_identity:
        preview = preview_profile_migration(directory, saves_root, current, request)
    assert preview.ready and preview.profile_count == len(selections)
    assert parse_identity.call_count < 10 * len(selections)


def test_uppercase_eos_filenames_are_migrated_without_losing_companions(environment) -> None:
    _directory, _saves_root, saves = environment
    canonical = ProfileIdentity(backend=NativePlatform.EOS, user_id="abcdef0123456789abcdef0123456789")
    for save in saves:
        for pointer in tuple((save / "Player").iterdir()):
            pointer.rename(pointer.with_name(pointer.name.replace(EOS.combined, canonical.combined.upper())))
        records = save / "players.xml"
        records.write_text(records.read_text().replace(EOS.user_id, canonical.user_id.upper()))
    current = inventory(environment)
    assert all(profile.identity == canonical and profile.suggested_target == STEAM for profile in current.profiles)
    migrate(environment, request_for(environment))
    for save in saves:
        assert (save / "Player" / f"{STEAM.combined}.ttp").is_file()
        assert (save / "Player" / STEAM.combined / "map-tile.png").read_bytes() == b"explored map data"


def test_canonical_identity_collisions_are_rejected(environment) -> None:
    _directory, _saves_root, saves = environment
    for identifier in ("abcdef0123456789abcdef0123456789", "ABCDEF0123456789ABCDEF0123456789"):
        (saves[0] / "Player" / f"EOS_{identifier}.ttp").write_bytes(b"ttp\0character")
    with pytest.raises(ValueError, match="Duplicate profile files"):
        inventory(environment)


def test_steam_ids_reject_non_ascii_digits() -> None:
    with pytest.raises(ValueError, match="Invalid Steam player ID"):
        ProfileIdentity(backend=NativePlatform.STEAM, user_id="７６５６１１９８００００００００１")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_profile_xml_rejects_dtds_in_supported_encodings(environment, encoding: str) -> None:
    _directory, _saves_root, saves = environment
    metadata = saves[0] / "Player" / f"{EOS.combined}.ttp.meta"
    content = '<?xml version="1.0"?><!DOCTYPE PlayerMetaInfo [<!ENTITY name "Injected">]><PlayerMetaInfo name="&name;"/>'
    metadata.write_bytes(content.encode(encoding))
    with pytest.raises(ValueError, match="must not contain a DTD"):
        inventory(environment)


@pytest.mark.parametrize("relative", ["players.xml", PROFILE_SAVE_MAPPING_NAME])
def test_special_profile_files_are_rejected_without_opening_them(environment, monkeypatch, relative: str) -> None:
    _directory, _saves_root, saves = environment
    pointer = saves[0] / relative
    pointer.unlink(missing_ok=True)
    os.mkfifo(pointer)
    original_open = Path.open

    def guarded_open(path: Path, *args, **kwargs):
        assert path != pointer, "Special files must be rejected before opening"
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    with pytest.raises(ValueError, match="regular file"):
        inventory(environment)


def test_selected_save_migrates_without_changing_other_save_or_backend(environment) -> None:
    directory, _saves_root, saves = environment
    request = request_for(environment, all_saves=False).model_copy(update={"switch_backend": False})
    result = migrate(environment, request)
    assert result.save_count == 1 and not result.backend_changed
    assert (saves[1] / "Player" / f"{EOS.combined}.ttp").is_file()
    assert not (saves[1] / PROFILE_SAVE_MAPPING_NAME).exists()
    assert "crossplatform=EOS" in (directory / "platform.cfg").read_text()


def test_destination_conflicts_require_explicit_replacement_and_are_backed_up(environment) -> None:
    directory, saves_root, saves = environment
    destination = saves[0] / "Player" / f"{STEAM.combined}.ttp"
    destination.write_bytes(b"ttp\0new empty character")
    extra = destination.with_name(STEAM.combined + ".map")
    extra.write_bytes(b"new character map")
    request = request_for(environment)
    current = inventory(environment)
    preview = preview_profile_migration(directory, saves_root, current, request)
    assert not preview.ready and len(preview.conflicts) == 1
    with pytest.raises(ValueError, match="explicitly allow replacement"):
        execute_profile_migration(directory, saves_root, current, ProfileMigrationExecution(migration=request, revision=preview.revision))
    assert destination.read_bytes() == b"ttp\0new empty character"
    result = migrate(environment, request_for(environment, replace=True))
    originals = list((Path(result.backup_path) / "original").iterdir())
    assert b"ttp\0new empty character" in [path.read_bytes() for path in originals]
    assert not extra.exists()


@pytest.mark.parametrize("changed", ["source", "destination", "players", "platform"])
def test_changed_inputs_invalidate_a_reviewed_migration(environment, changed: str) -> None:
    directory, saves_root, saves = environment
    current, request = inventory(environment), request_for(environment)
    preview = preview_profile_migration(directory, saves_root, current, request)
    pointer = {
        "source": saves[0] / "Player" / f"{EOS.combined}.ttp",
        "destination": saves[0] / "Player" / f"{STEAM.combined}.map",
        "players": saves[0] / "players.xml", "platform": directory / "platform.cfg",
    }[changed]
    if changed == "players":
        root = ET.parse(pointer).getroot()
        root.set("changed", "true")
        pointer.write_bytes(ET.tostring(root))
    elif changed == "platform":
        with pointer.open("a") as output:
            output.write("\n# changed\n")
    else:
        with pointer.open("ab") as output:
            output.write(b"\nchanged")
    with pytest.raises(ValueError, match="changed after preview"):
        execute_profile_migration(directory, saves_root, current, ProfileMigrationExecution(migration=request, revision=preview.revision))
    assert (saves[0] / "Player" / f"{EOS.combined}.ttp").exists()


@pytest.mark.parametrize("failed_write", [1, 3, 7, 12])
def test_failed_replacement_restores_all_originals(environment, monkeypatch: pytest.MonkeyPatch, failed_write: int) -> None:
    directory, saves_root, _saves = environment
    before = {pointer.relative_to(directory): pointer.read_bytes() for pointer in directory.rglob("*") if pointer.is_file()}
    calls = 0
    replace_file = profiles._replace_file

    def fail_once(source: Path, target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == failed_write:
            raise OSError("simulated disk failure")
        replace_file(source, target)

    monkeypatch.setattr(profiles, "_replace_file", fail_once)
    with pytest.raises(RuntimeError, match="simulated disk failure"):
        migrate(environment, request_for(environment))
    for relative, content in before.items():
        assert (directory / relative).read_bytes() == content
    assert not (directory / PROFILE_CATALOG_PATH).exists()
    assert not load_profile_catalog(saves_root).saves
    manifest = next((directory / profiles.PROFILE_BACKUP_PATH).glob("*/manifest.json"))
    assert json.loads(manifest.read_text())["state"] == "rolled_back"


def test_interrupted_transaction_recovers_before_the_next_launch(environment) -> None:
    directory, saves_root, saves = environment
    result = migrate(environment, request_for(environment))
    pointer = Path(result.backup_path) / "manifest.json"
    manifest = json.loads(pointer.read_text())
    manifest["state"] = "applying"
    (pointer.parent / "pending").touch()
    (pointer.parent / "staged").mkdir()
    (pointer.parent / "staged/0").write_bytes(b"leftover output")
    pointer.write_text(json.dumps(manifest))
    recover_profile_migrations(directory, saves_root)
    assert all((save / "Player" / f"{EOS.combined}.ttp").is_file() for save in saves)
    assert not (directory / PROFILE_CATALOG_PATH).exists()
    assert json.loads(pointer.read_text())["state"] == "rolled_back"
    assert not (pointer.parent / "staged").exists()


def test_cleanup_failure_retries_without_reporting_a_committed_migration_as_failed(environment, monkeypatch) -> None:
    directory, saves_root, saves = environment
    remove_tree = shutil.rmtree

    def fail_staging_cleanup(path: Path) -> None:
        if path.name == "staged":
            raise PermissionError("simulated cleanup failure")
        remove_tree(path)

    with monkeypatch.context() as scoped:
        scoped.setattr(profiles.shutil, "rmtree", fail_staging_cleanup)
        result = migrate(environment, request_for(environment))
    backup = Path(result.backup_path)
    assert json.loads((backup / "manifest.json").read_text())["state"] == "completed"
    assert (backup / "pending").exists() and (backup / "staged").exists()
    recover_profile_migrations(directory, saves_root)
    assert not (backup / "pending").exists() and not (backup / "staged").exists()
    assert all((save / "Player" / f"{STEAM.combined}.ttp").exists() for save in saves)


@pytest.mark.parametrize("invalid_destination", ["directory", "symlink"])
def test_invalid_recovery_destinations_are_rejected_before_any_files_change(environment, tmp_path, invalid_destination) -> None:
    directory, saves_root, saves = environment
    result = migrate(environment, request_for(environment))
    pointer = Path(result.backup_path) / "manifest.json"
    manifest = json.loads(pointer.read_text())
    manifest["state"] = "applying"
    pointer.write_text(json.dumps(manifest))
    (pointer.parent / "pending").touch()
    destination = saves[-1] / "players.xml"
    destination.unlink()
    if invalid_destination == "directory":
        destination.mkdir()
    else:
        destination.symlink_to(tmp_path / "external")
    with pytest.raises(ValueError, match="regular file|symbolic links"):
        recover_profile_migrations(directory, saves_root)
    assert "crossplatform=NONE" in (directory / "platform.cfg").read_text()
    assert (directory / PROFILE_CATALOG_PATH).exists()
    assert all((save / "Player" / f"{STEAM.combined}.ttp").exists() for save in saves)


def test_damaged_backup_refuses_recovery_without_overwriting_current_files(environment) -> None:
    directory, saves_root, saves = environment
    result = migrate(environment, request_for(environment))
    pointer = Path(result.backup_path) / "manifest.json"
    manifest = json.loads(pointer.read_text())
    manifest["state"] = "applying"
    (pointer.parent / "pending").touch()
    pointer.write_text(json.dumps(manifest))
    backup_file = next((Path(result.backup_path) / "original").iterdir())
    backup_file.write_bytes(b"corrupted backup")
    with pytest.raises(ValueError, match="backup is damaged"):
        recover_profile_migrations(directory, saves_root)
    assert all((save / "Player" / f"{STEAM.combined}.ttp").is_file() for save in saves)


def test_identity_history_survives_save_export_and_installation_relocation(environment, tmp_path: Path) -> None:
    _directory, _saves_root, saves = environment
    migrate(environment, request_for(environment))
    restored = tmp_path / "restored/Saves/AnotherWorld/AnotherSave"
    shutil.copytree(saves[0], restored)
    catalog = load_profile_catalog(restored.parents[1])
    assert catalog.saves[0].save_id == "AnotherWorld/AnotherSave"
    assert catalog.saves[0].identities[0].steam == STEAM


@pytest.mark.parametrize("relative", ["Player/" + EOS.combined + ".ttp", "players.xml", "Player/" + STEAM.combined])
def test_profile_migration_rejects_symbolic_links(environment, tmp_path: Path, relative: str) -> None:
    _directory, _saves_root, saves = environment
    pointer = saves[0] / relative
    if pointer.exists():
        pointer.unlink()
    external = tmp_path / "outside"
    external.write_bytes(b"ttp\0outside character")
    pointer.symlink_to(external)
    with pytest.raises(ValueError, match="symbolic links"):
        migrate(environment, request_for(environment))
    assert external.read_bytes() == b"ttp\0outside character"


def test_legacy_game_cannot_migrate_back_to_eos(environment) -> None:
    directory, saves_root, _saves = environment
    migrate(environment, request_for(environment))
    request = request_for(environment, reverse=True)
    with pytest.raises(ValueError, match="Cannot migrate to EOS"):
        preview_profile_migration(directory, saves_root, inventory(environment, version="2.6"), request)


def test_unresolved_and_ambiguous_accounts_are_never_matched_by_player_name(environment, tmp_path: Path) -> None:
    directory, saves_root, saves = environment
    for save in saves:
        (save / "players.xml").unlink()
        (save / "Player" / f"{EOS.combined}.ttp.meta").unlink()
    assert all(profile.suggested_target is None for profile in inventory(environment).profiles)
    log_file = tmp_path / "auth.log"
    log_file.write_text(f"[Auth] PlayerName authorization successful: PltfmId='{STEAM.combined}', CrossId='{EOS.combined}'\n")
    resolved = profile_inventory(directory, saves_root, saves, active_save=None, version=AppVersion(main="3.5"), branch_id=None, logs=(log_file,))
    assert all(profile.suggested_target == STEAM for profile in resolved.profiles)
    with log_file.open("a") as output:
        output.write(f"[Auth] PlayerName authorization successful: PltfmId='{OTHER_STEAM.combined}', CrossId='{EOS.combined}'\n")
    ambiguous = profile_inventory(directory, saves_root, saves, active_save=None, version=AppVersion(main="3.5"), branch_id=None, logs=(log_file,))
    assert all(profile.suggested_target is None for profile in ambiguous.profiles)


def test_conflicting_admin_permissions_block_migration(environment) -> None:
    _directory, saves_root, _saves = environment
    pointer = saves_root / "serveradmin.xml"
    root = ET.parse(pointer).getroot()
    ET.SubElement(root.find("admins"), "user", platform="Steam", userid=STEAM.user_id, permission_level="1000")
    pointer.write_bytes(ET.tostring(root))
    with pytest.raises(ValueError, match="manual reconciliation"):
        migrate(environment, request_for(environment))


def test_matching_admin_entries_merge_without_changing_access(environment) -> None:
    _directory, saves_root, _saves = environment
    pointer = saves_root / "serveradmin.xml"
    root = ET.parse(pointer).getroot()
    ET.SubElement(root.find("admins"), "user", platform="Steam", userid=STEAM.user_id, permission_level="0")
    pointer.write_bytes(ET.tostring(root))
    migrate(environment, request_for(environment))
    admins = ET.parse(pointer).getroot().findall("admins/user")
    assert len(admins) == 1
    assert admins[0].attrib == {"platform": "Steam", "userid": STEAM.user_id, "permission_level": "0"}


def test_destination_player_record_alone_is_a_conflict(environment) -> None:
    directory, saves_root, saves = environment
    pointer = saves[0] / "players.xml"
    root = ET.parse(pointer).getroot()
    ET.SubElement(root, "player", platform="Steam", userid=STEAM.user_id, playername="Fresh character")
    pointer.write_bytes(ET.tostring(root))
    request = request_for(environment)
    preview = preview_profile_migration(directory, saves_root, inventory(environment), request)
    assert not preview.ready
    assert preview.conflicts[0].sample_files == ("players.xml",)
    migrate(environment, request_for(environment, replace=True))
    assert len(ET.parse(pointer).getroot().findall("player")) == 1


def test_unknown_game_version_allows_steam_but_does_not_offer_eos(environment) -> None:
    directory, saves_root, saves = environment
    current = profile_inventory(directory, saves_root, saves, active_save=None, version=None, branch_id=None)
    assert not current.eos_available and current.eos_unavailable_reason
    assert preview_profile_migration(directory, saves_root, current, request_for(environment)).ready


def test_insufficient_disk_space_fails_before_creating_backup_or_changing_profiles(environment, monkeypatch) -> None:
    directory, _saves_root, saves = environment

    def insufficient(_directory: Path, _size: int) -> None:
        raise ValueError("Insufficient free disk space")

    monkeypatch.setattr(profiles, "require_free_disk_space", insufficient)
    with pytest.raises(ValueError, match="Insufficient"):
        migrate(environment, request_for(environment))
    assert not (directory / profiles.PROFILE_BACKUP_PATH).exists()
    assert all((save / "Player" / f"{EOS.combined}.ttp").exists() for save in saves)


def test_separate_save_disk_reserves_all_destination_files(external_environment, monkeypatch) -> None:
    directory, saves_root, saves = external_environment
    migrate(external_environment, request_for(external_environment))
    for save in saves:
        (save / "Player" / f"{STEAM.combined}.ttp").write_bytes(b"ttp\0" + b"x" * 100_000)
    original_stat = Path.stat

    def separate_disk(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        result = original_stat(path, follow_symlinks=follow_symlinks)
        if path == saves_root:
            values = list(result)
            values[2] += 1
            return os.stat_result(values)
        return result

    def limited_space(path: Path, size: int) -> None:
        if path == saves_root and size > 150_000:
            raise profiles.InsufficientDiskSpaceError("simulated full disk")

    monkeypatch.setattr(Path, "stat", separate_disk)
    monkeypatch.setattr(profiles, "require_free_disk_space", limited_space)
    previous_backups = tuple((directory / profiles.PROFILE_BACKUP_PATH).iterdir())
    with pytest.raises(profiles.InsufficientDiskSpaceError, match="migration and its backup"):
        migrate(external_environment, request_for(external_environment, reverse=True))
    assert tuple((directory / profiles.PROFILE_BACKUP_PATH).iterdir()) == previous_backups
    assert all((save / "Player" / f"{STEAM.combined}.ttp").exists() for save in saves)


def test_recovery_refuses_a_changed_external_save_directory(external_environment, tmp_path: Path) -> None:
    directory, _saves_root, saves = external_environment
    result = migrate(external_environment, request_for(external_environment))
    pointer = Path(result.backup_path) / "manifest.json"
    manifest = json.loads(pointer.read_text())
    manifest["state"] = "applying"
    pointer.write_text(json.dumps(manifest))
    (pointer.parent / "pending").touch()
    other_root = tmp_path / "different-saves"
    other_root.mkdir()
    with pytest.raises(ValueError, match="original save directory"):
        recover_profile_migrations(directory, other_root)
    assert not tuple(other_root.iterdir())
    assert all((save / "Player" / f"{STEAM.combined}.ttp").exists() for save in saves)


def test_restoring_an_unmigrated_save_clears_its_old_runtime_mapping(environment) -> None:
    directory, saves_root, saves = environment
    migrate(environment, request_for(environment))
    for save in saves:
        (save / PROFILE_SAVE_MAPPING_NAME).unlink()
    sync_profile_migration_mod(directory, saves_root)
    runtime_xml = directory / PROFILE_MIGRATION_MOD.relative_directory / "Profiles.xml"
    assert not ET.parse(runtime_xml).getroot().findall("save")


def test_ownership_mod_is_protected_and_excluded_from_client_packs(environment) -> None:
    from apps._config import Mod_Config, ModType
    from apps.sevendays import Mod_7D2D

    directory, _saves_root, _saves = environment
    migrate(environment, request_for(environment))
    mod = Mod_7D2D(Mod_Config(name=PROFILE_MIGRATION_MOD.directory_name, directory=directory / "Mods"))
    assert mod.mod_type is ModType.YUKIBOT and mod.is_protected
    assert not mod.client_pack_eligible
    with pytest.raises(ValueError, match="managed in Properties"):
        mod.require_file_mutation()


def test_invalid_paths_flags_and_duplicate_destinations_are_rejected() -> None:
    with pytest.raises(ValueError):
        ProfileSelection(save_id="../outside", source=EOS, target=STEAM)
    with pytest.raises(ValueError):
        ProfileSelection.model_validate({"save_id": "World/Main", "source": EOS, "target": STEAM, "replace_existing": "false"})
    selection = ProfileSelection(save_id="World/Main", source=EOS, target=STEAM)
    with pytest.raises(ValueError, match="unique"):
        ProfileMigrationRequest(target_backend=NativePlatform.STEAM, profiles=(selection, selection))


def test_sync_restores_ownership_runtime_and_uses_relocated_save_paths(environment) -> None:
    directory, saves_root, _saves = environment
    migrate(environment, request_for(environment))
    runtime = directory / PROFILE_MIGRATION_MOD.relative_directory / "Yukibot.Profiles.dll"
    original = runtime.read_bytes()
    runtime.write_bytes(b"damaged runtime")
    sync_profile_migration_mod(directory, saves_root)
    assert runtime.read_bytes() == original
    modified = runtime.stat().st_mtime_ns
    sync_profile_migration_mod(directory, saves_root)
    assert runtime.stat().st_mtime_ns == modified


def test_cancelled_migration_holds_maintenance_and_storage_guards_until_worker_stops(environment) -> None:
    async def exercise() -> None:
        directory, _saves_root, _saves = environment
        app = object.__new__(SevenDays)
        app._profile_storage_lock = Lock()
        app.directory = directory
        app._maintenance_lock = asyncio.Lock()
        app.check_running = lambda: False
        app.invalidate_client_pack_content = Mock()
        started, release = Event(), Event()

        def blocked(_request: ProfileMigrationExecution) -> profiles.ProfileMigrationResult:
            started.set()
            if not release.wait(3):
                raise TimeoutError("Worker was not released")
            return profiles.ProfileMigrationResult(
                message="Migrated.", backup_path="backup", profile_count=1, save_count=1, backend_changed=True,
            )

        app._execute_profile_migration = blocked
        request = ProfileMigrationExecution(migration=request_for(environment), revision="a" * 64)
        task = asyncio.create_task(app.migrate_player_profiles(request))
        try:
            async with asyncio.timeout(2):
                while not started.is_set():
                    await asyncio.sleep(0.005)
            for action in (
                lambda: app.write_config_file("platform/platform.cfg", "platform=Steam\ncrossplatform=NONE\n"),
                lambda: app.delete_save_file(file_id="unused"),
                lambda: app.upload_save_file(root_id="unused", upload_name="save.zip", source_path=directory / "unused"),
            ):
                with pytest.raises(RuntimeError, match="migration is in progress"):
                    action()
            with pytest.raises(RuntimeError, match="maintenance"):
                await app.start()
            with pytest.raises(RuntimeError, match="maintenance"):
                async with app.instance_deletion_guard():
                    pytest.fail("Deletion entered during migration")
            task.cancel()
            await asyncio.sleep(0.02)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done() and app._profile_migration_active and app._maintenance_lock.locked()
            assert app._profile_storage_lock.locked()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not app._profile_migration_active and not app._maintenance_lock.locked()
        app.invalidate_client_pack_content.assert_called_once()

    asyncio.run(exercise())


def test_profile_review_excludes_a_config_write_already_running_on_another_thread(environment) -> None:
    app = object.__new__(SevenDays)
    app._profile_storage_lock = Lock()
    app._maintenance_lock = asyncio.Lock()
    app.check_running = lambda: False
    app._preview_profile_migration = Mock()
    started, release = Event(), Event()

    def blocked_write(*_args: object) -> None:
        started.set()
        if not release.wait(3):
            raise TimeoutError("Config write was not released")

    with patch.object(App, "write_config_file", side_effect=blocked_write), ThreadPoolExecutor(max_workers=1) as executor:
        writing = executor.submit(app.write_config_file, "platform/platform.cfg", "updated")
        try:
            assert started.wait(2)
            with pytest.raises(RuntimeError, match="maintenance"):
                asyncio.run(app.preview_player_profile_migration(request_for(environment)))
            app._preview_profile_migration.assert_not_called()
        finally:
            release.set()
        writing.result(timeout=2)
    assert not app._profile_storage_lock.locked()


def test_steam_update_finalisation_excludes_profile_review_startup_and_deletion() -> None:
    async def exercise() -> None:
        app = object.__new__(SevenDays)
        app._maintenance_lock = asyncio.Lock()
        app.updater = Mock()
        app.updater.status.return_value = AppUpdateStatus(state=AppUpdateState.RUNNING, summary="Detecting installed version")
        app._start = AsyncMock()
        app._profile_inventory = Mock()
        for operation in (app.start, app.player_profiles):
            with pytest.raises(RuntimeError, match="maintenance"):
                await operation()
        with pytest.raises(RuntimeError, match="maintenance"):
            async with app.instance_deletion_guard():
                pytest.fail("Deletion entered before update finalisation")
        assert not app._maintenance_lock.locked()
        app._start.assert_not_awaited()
        app._profile_inventory.assert_not_called()
    asyncio.run(exercise())
