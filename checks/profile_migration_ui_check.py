from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from nicegui import ui
from nicegui.elements.checkbox import Checkbox
from nicegui.elements.select import Select

from apps.sevendays.platform_config import NativePlatform
from apps.sevendays.profiles import (
    PlayerProfile, ProfileConflict, ProfileIdentity, ProfileInventory, ProfileMigrationPreview,
    ProfileMigrationResult, ProfileSave,
)
from checks.mod_page_helpers import button_by_text, native_ui_client, page_context
from web_dash.nicegui_protocols import _cast_mod_web_route_ui
from web_dash.profile_migration import ProfileMigrationDialog


STEAM = ProfileIdentity(backend=NativePlatform.STEAM, user_id="76561198000000001")
EOS = ProfileIdentity(backend=NativePlatform.EOS, user_id="00020000000000000000000000000001")


def render_dialog() -> tuple[ProfileMigrationDialog, AsyncMock, AsyncMock]:
    page = page_context(_cast_mod_web_route_ui(ui))
    saves = (ProfileSave(id="World/Main", active=True), ProfileSave(id="World/Secondary", active=False))
    inventory = ProfileInventory(
        saves=saves, profiles=tuple(PlayerProfile(
            save_id=save.id, identity=EOS, player_name="Example", suggested_target=STEAM,
            file_count=1,
        ) for save in saves), current_backend=NativePlatform.EOS, eos_available=True,
    )
    preview = AsyncMock(return_value=ProfileMigrationPreview(
        revision="a" * 64, profile_count=2, save_count=2, changed_file_count=10, conflicts=(), backend_changed=True,
    ))
    migrate = AsyncMock(return_value=ProfileMigrationResult(
        message="Migrated 2 profiles.", backup_path="/server/.yukibot/profile-migrations/backup",
        profile_count=2, save_count=2, backend_changed=True,
    ))
    return ProfileMigrationDialog(ui=page.ui, load=AsyncMock(return_value=inventory), preview=preview, migrate=migrate), preview, migrate


def test_all_saves_and_backend_switch_default_on_and_migration_requires_review() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify"):
            dialog, preview, migrate = render_dialog()
            await dialog.open()
            saves = next(element for element in client.elements.values() if isinstance(element, Select) and element.label == "Saves")
            switch = next(element for element in client.elements.values() if isinstance(element, Checkbox) and element.text.startswith("Switch server backend"))
            assert saves.value == ["World/Main", "World/Secondary"]
            assert switch.value is True
            assert not button_by_text(client, "Migrate").enabled
            await dialog._execute()
            migrate.assert_not_awaited()
            await dialog._review()
            request = preview.await_args.args[0]
            assert request.switch_backend and len(request.profiles) == 2
            assert button_by_text(client, "Migrate").enabled
            await dialog._execute()
            assert migrate.await_args.args[0].migration == request
            assert migrate.await_args.args[0].revision == "a" * 64
            assert not button_by_text(client, "Migrate").enabled
            assert not button_by_text(client, "Review").enabled
            assert not saves.enabled and not switch.enabled
            assert all(not row.selected.enabled and not row.target.enabled for row in dialog._rows)
            assert button_by_text(client, "Close").enabled

    asyncio.run(check())


def test_already_migrated_ul_repairs_are_labelled_and_keep_the_recorded_destination() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify"):
            dialog, preview, migrate = render_dialog()
            inventory = await dialog._load()
            dialog._load = AsyncMock(return_value=inventory.model_copy(update={
                "profiles": tuple(profile.model_copy(update={"ul_repair_only": True}) for profile in inventory.profiles),
                "current_backend": NativePlatform.STEAM,
            }))
            await dialog.open()
            assert all(row.target.props.get("readonly") for row in dialog._rows)
            assert all(row.replace.text == "Replace existing UL progression (backed up)" for row in dialog._rows)
            assert any(getattr(element, "text", "") == "Repair UL data for an already migrated character." for element in client.elements.values())
            migrate.assert_not_awaited()
            await dialog._review()
            assert all(selection.target == STEAM for selection in preview.await_args.args[0].profiles)
            await dialog._execute()
            migrate.assert_awaited_once()

    asyncio.run(check())


def test_filtering_saves_preserves_entered_ids_and_exclusions_without_rebuilding_controls() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify"):
            dialog, preview, _migrate = render_dialog()
            await dialog.open()
            saves = next(element for element in client.elements.values() if isinstance(element, Select) and element.label == "Saves")
            first, second = dialog._rows
            first.selected.set_value(False)
            second.target.set_value("76561198000000002")
            original_elements = set(client.elements)
            saves.set_value(["World/Main"])
            assert not second.container.visible and first.container.visible
            assert not button_by_text(client, "Review").enabled
            await dialog._review()
            preview.assert_not_awaited()
            saves.set_value(["World/Secondary"])
            await dialog._review()
            request = preview.await_args.args[0]
            assert len(request.profiles) == 1 and request.profiles[0].save_id == "World/Secondary"
            assert request.profiles[0].target.user_id == "76561198000000002"
            saves.set_value(["World/Main", "World/Secondary"])
            assert not first.selected.value
            assert set(client.elements) == original_elements
            assert dialog._reviewed is None

    asyncio.run(check())


def test_empty_save_selection_disables_review_and_restoring_it_retains_rows() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify"):
            dialog, _preview, _migrate = render_dialog()
            await dialog.open()
            saves = next(element for element in client.elements.values() if isinstance(element, Select) and element.label == "Saves")
            saves.set_value([])
            assert not button_by_text(client, "Review").enabled
            assert dialog._empty_notice.visible
            assert dialog._empty_notice.text == "Select at least one save."
            assert not dialog._feedback.visible
            assert not button_by_text(client, "Migrate").visible
            saves.set_value(["World/Main"])
            assert button_by_text(client, "Review").enabled
            assert not dialog._empty_notice.visible
            assert sum(row.container.visible for row in dialog._rows) == 1

    asyncio.run(check())


def test_empty_inventory_and_existing_backend_have_distinct_empty_states() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify"):
            dialog, _preview, _migrate = render_dialog()
            current = await dialog._load()
            for profiles, message in (
                ((), "No player profiles found in the selected saves."),
                (tuple(profile.model_copy(update={"identity": STEAM}) for profile in current.profiles),
                 "Profiles in the selected saves already use Steam."),
            ):
                dialog._load.return_value = current.model_copy(update={
                    "profiles": profiles, "eos_available": False, "current_backend": NativePlatform.STEAM,
                })
                await dialog.open()
                assert dialog._empty_notice.text == message
                assert dialog._empty_notice.visible
                assert not dialog._switch_section.visible
                assert not dialog._feedback.visible
                assert not button_by_text(client, "Review").visible
                assert not button_by_text(client, "Migrate").visible
                assert button_by_text(client, "Close").enabled

    asyncio.run(check())


def test_destination_conflict_requires_consent_and_editing_id_clears_it() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify"):
            dialog, preview, migrate = render_dialog()
            preview.return_value = ProfileMigrationPreview(
                revision="b" * 64, profile_count=2, save_count=2, changed_file_count=10, backend_changed=True,
                conflicts=(ProfileConflict(save_id="World/Main", target=STEAM, file_count=1, sample_files=("Player/new.ttp",), replacement_allowed=False),),
            )
            await dialog.open()
            await dialog._review()
            assert not button_by_text(client, "Migrate").enabled
            assert dialog._rows[0].replace.visible
            dialog._rows[0].replace.set_value(True)
            assert dialog._reviewed is None
            preview.return_value = preview.return_value.model_copy(update={
                "conflicts": (preview.return_value.conflicts[0].model_copy(update={"replacement_allowed": True}),),
            })
            await dialog._review()
            assert preview.await_args.args[0].profiles[0].replace_existing
            assert button_by_text(client, "Migrate").enabled
            dialog._rows[0].target.set_value("76561198000000002")
            assert not dialog._rows[0].replace.value
            assert dialog._reviewed is None
            assert not button_by_text(client, "Migrate").enabled
            await dialog._execute()
            migrate.assert_not_awaited()

    asyncio.run(check())


def test_edits_during_preview_discard_the_old_response() -> None:
    async def check() -> None:
        with native_ui_client() as client, patch.object(ui, "notify"):
            dialog, preview, migrate = render_dialog()
            started, release = asyncio.Event(), asyncio.Event()
            result = preview.return_value

            async def blocked(_request):
                started.set()
                await release.wait()
                return result

            preview.side_effect = blocked
            await dialog.open()
            pending = asyncio.create_task(dialog._review())
            async with asyncio.timeout(2):
                await started.wait()
                dialog._rows[0].target.set_value("76561198000000002")
                release.set()
                await pending
            assert dialog._reviewed is None
            assert not button_by_text(client, "Migrate").enabled
            migrate.assert_not_awaited()

    asyncio.run(check())


def test_invalid_destination_ids_are_rejected_before_preview() -> None:
    async def check() -> None:
        with native_ui_client(), patch.object(ui, "notify") as notify:
            dialog, preview, migrate = render_dialog()
            await dialog.open()
            dialog._rows[0].target.set_value("../other-player")
            await dialog._review()
            preview.assert_not_awaited()
            migrate.assert_not_awaited()
            assert "Cannot review migration" in notify.call_args.args[0]

    asyncio.run(check())
