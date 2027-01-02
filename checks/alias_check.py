from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import AsyncMock, Mock, create_autospec, patch

import hikari
import lightbulb
from hikari_ui import EditorRequest, ModalRequest

import authority_service
import cmd_alias
import identity
from _manager import App_Manager
from _security import Access_Control, Power_Level
from checks.identity_helpers import make_name_cache
from profile_models import AccessSnapshot

_USER = hikari.Snowflake(42)


def _alias_acl() -> Access_Control:
    return Mock(spec=Access_Control, LvL=Power_Level, perm_check=AsyncMock(return_value=True))


def _modal_request(*, action: str, values: dict[str, str] | None = None) -> ModalRequest:
    return ModalRequest(
        action=action,
        user_id=_USER,
        scope_id=_USER,
        values={} if values is None else values,
        interaction=Mock(spec=hikari.ModalInteraction, locale=hikari.Locale.EN_US, guild_locale=hikari.Locale.EN_US),
    )


def _editor_request(
    *, action: str, values: tuple[str, ...] = (), interaction: hikari.ComponentInteraction | None = None,
) -> EditorRequest:
    return EditorRequest(
        action=action,
        user_id=_USER,
        scope_id=_USER,
        values=values,
        locale=hikari.Locale.EN_US,
        interaction=interaction or Mock(spec=hikari.ComponentInteraction),
    )


def _component_custom_ids(components: list[hikari.api.MessageActionRowBuilder]) -> tuple[str, ...]:
    custom_ids: list[str] = []
    for row in components:
        for component in row.components:
            custom_id = getattr(cast(object, component), "custom_id", None)
            if isinstance(custom_id, str):
                custom_ids.append(custom_id)
    return tuple(custom_ids)


def _select_options(
    components: list[hikari.api.MessageActionRowBuilder],
    *,
    placeholder: str,
) -> tuple[hikari.api.SelectOptionBuilder, ...]:
    for row in components:
        for component in row.components:
            if getattr(component, "placeholder", None) == placeholder:
                return tuple(cast(hikari.api.TextSelectMenuBuilder[object], component).options)
    raise AssertionError(f"Missing select with placeholder {placeholder!r}")


class AliasTargetResolutionTests(unittest.IsolatedAsyncioTestCase):
    def test_alias_editor_paginates_names_and_resets_inactive_sections(self) -> None:
        cache = make_name_cache(Path(self.enterContext(TemporaryDirectory())) / "discord_names.json")
        cache.by_id = {
            42: identity.UserNames(
                account="TestUser",
                names={"Known Name"},
                nicknames={f"General Alias {index:02d}" for index in range(30)},
            )
        }
        service = cmd_alias.AliasEditorService()

        alias_view = service._build_view(
            names_cache=cache,
            target_user_id=42,
            state=cmd_alias.AliasEditorState(section=cmd_alias.AliasEditorSection.ALIASES, page=1),
        )
        overview = service._build_view(
            names_cache=cache,
            target_user_id=42,
            state=cmd_alias.AliasEditorState(section=cmd_alias.AliasEditorSection.OVERVIEW, page=1),
        )

        self.assertEqual(alias_view.account_name, "TestUser")
        self.assertEqual(alias_view.known_names, ("Known Name",))
        self.assertEqual(
            alias_view.general_aliases.visible, tuple(f"General Alias {index:02d}" for index in range(25, 30))
        )
        self.assertEqual(alias_view.general_aliases.total_count, 30)
        self.assertEqual(alias_view.current_page_state.page, 1)
        self.assertEqual(alias_view.current_page_state.total_pages, 2)
        self.assertEqual(alias_view.display_overrides.page_state.page, 0)
        self.assertEqual(alias_view.linked_accounts.page_state.page, 0)
        self.assertEqual(overview.general_aliases.page_state.page, 0)
        self.assertEqual(overview.current_page_state.page, 0)

    async def test_discord_username_autocomplete_returns_only_accounts(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            cache.by_id = {
                1: identity.UserNames(account="AlphaUser", global_name="Alpha Global", nicknames={"AliasOne"}),
                2: identity.UserNames(account="BetaUser", global_name="Beta Global"),
                3: identity.UserNames(global_name="Gamma Global", nicknames={"GammaAlias"}),
            }
            respond = AsyncMock()

            await cmd_alias.ac_discord_usernames(
                Mock(spec=lightbulb.AutocompleteContext, focused=Mock(value="user"), respond=respond),
                cache,
            )

        respond.assert_awaited_once_with(["AlphaUser", "BetaUser"])

    async def test_discord_username_autocomplete_filters_and_limits_results(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            cache.by_id = {
                index: identity.UserNames(account=f"Alpha{index:02d}")
                for index in range(30)
            }
            respond = AsyncMock()

            await cmd_alias.ac_discord_usernames(
                Mock(spec=lightbulb.AutocompleteContext, focused=Mock(value="alpha"), respond=respond),
                cache,
            )

        respond.assert_awaited_once()
        assert respond.await_args is not None
        suggestions = respond.await_args.args[0]
        self.assertEqual(len(suggestions), 25)
        self.assertEqual(suggestions[0], "Alpha00")
        self.assertEqual(suggestions[-1], "Alpha24")

    async def test_raw_numeric_target_creates_manual_name_cache_entry(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")

            user_id = await cmd_alias._resolve_alias_target_user_id(
                actor_user_id=1,
                requested_user="123456789012345678",
                target_display_name="Web Alice",
                acl=_alias_acl(),
                names_cache=cache,
            )

            self.assertEqual(user_id, 123456789012345678)
            self.assertTrue(cache.is_manual_user(user_id))
            self.assertEqual(cache.cached_display_name(user_id), "Web Alice")

    async def test_raw_numeric_target_rejects_invalid_discord_snowflake(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")

            with self.assertRaisesRegex(ValueError, "valid positive snowflake"):
                await cmd_alias._resolve_alias_target_user_id(
                    actor_user_id=1,
                    requested_user=str(int(hikari.Snowflake.max()) + 1),
                    acl=_alias_acl(),
                    names_cache=cache,
                )

            self.assertEqual(cache.by_id, {})

    async def test_manual_name_is_rejected_for_resolved_target(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            cache.by_id = {
                123: identity.UserNames(
                    account="tester",
                    global_name="Tester",
                    names={"tester", "Tester"},
                )
            }
            cache._rebuild_aliases()

            with self.assertRaisesRegex(
                ValueError,
                r"`manual_name` is only valid for a raw Discord user ID that is not already in the name cache\.",
            ):
                await cmd_alias._resolve_alias_target_user_id(
                    actor_user_id=1,
                    requested_user="Tester",
                    target_display_name="Web Tester",
                    acl=_alias_acl(),
                    names_cache=cache,
                )

    async def test_display_override_modal_sets_shared_display_name(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            manager = create_autospec(App_Manager, instance=True)
            manager.apps = {}
            service = cmd_alias.AliasEditorService()

            response = await service._on_display_override_modal_submit(
                _modal_request(
                    action=service._action_codec.build(
                        cmd_alias.AliasActionKind.SET_DISPLAY_OVERRIDE,
                        page=0,
                    ),
                    values={cmd_alias._DISPLAY_OVERRIDE_MODAL_FIELD_ID: "Portal Alice"},
                ),
                {"names_cache": cache, "manager": manager},
            )

            self.assertIsNotNone(response)
            assert response is not None
            self.assertEqual(response.response_type, hikari.ResponseType.MESSAGE_CREATE)
            self.assertEqual(response.flags, hikari.MessageFlag.EPHEMERAL)
            self.assertEqual(cache.get_display_override(42), "Portal Alice")

    async def test_steam_modal_sets_platform_id(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            manager = create_autospec(App_Manager, instance=True)
            manager.apps = {}
            service = cmd_alias.AliasEditorService()

            response = await service._on_steam_modal_submit(
                _modal_request(
                    action=service._build_section_state_action(
                        cmd_alias.AliasActionKind.SET_STEAM,
                        cmd_alias.AliasEditorState(section=cmd_alias.AliasEditorSection.LINKED_ACCOUNTS, page=0),
                    ),
                    values={cmd_alias._STEAM_MODAL_FIELD_ID: "76561198000000001"},
                ),
                {"names_cache": cache, "manager": manager},
            )

            self.assertIsNotNone(response)
            assert response is not None
            self.assertEqual(response.response_type, hikari.ResponseType.MESSAGE_CREATE)
            self.assertEqual(cache.get_platform_id(42, "steam"), "76561198000000001")

    async def test_steam_input_accepts_profiles_url(self) -> None:
        service = cmd_alias.AliasEditorService()

        result = await service._resolve_steam_input("https://steamcommunity.com/profiles/76561198215517873/")

        self.assertEqual(result, "76561198215517873")

    async def test_steam_input_resolves_vanity_url(self) -> None:
        service = cmd_alias.AliasEditorService()

        with patch.object(service, "_resolve_steam_vanity", new=AsyncMock(return_value="76561198215517873")) as resolve_mock:
            result = await service._resolve_steam_input("https://steamcommunity.com/id/APasz/")

        self.assertEqual(result, "76561198215517873")
        resolve_mock.assert_awaited_once_with("APasz")

    async def test_steam_vanity_lookup_validates_response_shape(self) -> None:
        service = cmd_alias.AliasEditorService()
        steam_id = "76561198215517873"
        with patch("cmd_alias.config.env_opt", return_value="test-key"), patch("cmd_alias.aiohttp.ClientSession.get") as get:
            response = Mock(spec=cmd_alias.aiohttp.ClientResponse)
            get.return_value.__aenter__.return_value = response
            response.json = AsyncMock()
            for success in (1, "1"):
                response.json.return_value = {"response": {"success": success, "steamid": steam_id}}
                self.assertEqual(await service._resolve_steam_vanity("APasz"), steam_id)
            for payload in (
                [],
                {"response": []},
                {"response": {"success": True, "steamid": steam_id}},
                {"response": {"success": "unknown"}},
            ):
                response.json.return_value = payload
                with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "invalid response"):
                    await service._resolve_steam_vanity("APasz")
            response.json.return_value = {"response": {"success": 42}}
            with self.assertRaisesRegex(ValueError, "was not found"):
                await service._resolve_steam_vanity("APasz")

    async def test_steam_lookup_cannot_update_a_recreated_profile(self) -> None:
        async def resolve(_: str) -> str:
            authority_service.access = AccessSnapshot(generations={int(_USER): 1})
            return "76561198000000000"

        service = cmd_alias.AliasEditorService()
        with (
            TemporaryDirectory() as tmp,
            patch.object(authority_service, "access", AccessSnapshot()),
            patch.object(service, "_resolve_steam_input", new=resolve),
        ):
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            request = _modal_request(action=service._action_codec.build(cmd_alias.AliasActionKind.SET_STEAM, page=0))
            response = await service._on_steam_modal_submit(request, {"names_cache": cache})
            self.assertIsNotNone(response)
            self.assertNotIn(42, cache.by_id)

    async def test_minecraft_profile_modal_sets_alias_and_uuid(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            manager = create_autospec(App_Manager, instance=True)
            manager.apps = {}
            service = cmd_alias.AliasEditorService()

            response = await service._on_minecraft_profile_modal_submit(
                _modal_request(
                    action=service._build_section_state_action(
                        cmd_alias.AliasActionKind.SET_MINECRAFT_PROFILE,
                        cmd_alias.AliasEditorState(section=cmd_alias.AliasEditorSection.LINKED_ACCOUNTS, page=0),
                    ),
                    values={
                        cmd_alias._MINECRAFT_PROFILE_NAME_FIELD_ID: "Alice",
                        cmd_alias._MINECRAFT_PROFILE_UUID_FIELD_ID: "123E4567E89B12D3A456426614174000",
                    },
                ),
                {"names_cache": cache, "manager": manager},
            )

            self.assertIsNotNone(response)
            self.assertEqual(
                cache.by_id[42].games["minecraft"],
                ("Alice", "123e4567-e89b-12d3-a456-426614174000"),
            )

    async def test_minecraft_profile_modal_looks_up_uuid_from_username(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            manager = create_autospec(App_Manager, instance=True)
            manager.apps = {}
            service = cmd_alias.AliasEditorService()

            with patch.object(
                service,
                "_lookup_minecraft_profiles",
                new=AsyncMock(
                    return_value=(
                        cmd_alias.MinecraftLookupCandidate(
                            name="APasz",
                            uuid="123e4567-e89b-12d3-a456-426614174000",
                        ),
                    )
                ),
            ):
                response = await service._on_minecraft_profile_modal_submit(
                    _modal_request(
                        action=service._action_codec.build(cmd_alias.AliasActionKind.SET_MINECRAFT_PROFILE, page=0),
                        values={
                            cmd_alias._MINECRAFT_PROFILE_NAME_FIELD_ID: "apasz",
                            cmd_alias._MINECRAFT_PROFILE_UUID_FIELD_ID: "",
                        },
                    ),
                    {"names_cache": cache, "manager": manager},
                )

            self.assertIsNotNone(response)
            self.assertEqual(
                cache.by_id[42].games["minecraft"],
                ("APasz", "123e4567-e89b-12d3-a456-426614174000"),
            )

    async def test_minecraft_profile_lookup_multiple_results_requires_selection(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            manager = create_autospec(App_Manager, instance=True)
            manager.apps = {}
            service = cmd_alias.AliasEditorService()
            candidates = (
                cmd_alias.MinecraftLookupCandidate("Alice", "123e4567-e89b-12d3-a456-426614174000"),
                cmd_alias.MinecraftLookupCandidate("Alice_", "123e4567-e89b-12d3-a456-426614174001"),
            )

            with patch.object(service, "_lookup_minecraft_profiles", new=AsyncMock(return_value=candidates)):
                response = await service._on_minecraft_profile_modal_submit(
                    _modal_request(
                        action=service._action_codec.build(cmd_alias.AliasActionKind.SET_MINECRAFT_PROFILE, page=0),
                        values={
                            cmd_alias._MINECRAFT_PROFILE_NAME_FIELD_ID: "alice",
                            cmd_alias._MINECRAFT_PROFILE_UUID_FIELD_ID: "",
                        },
                    ),
                    {"names_cache": cache, "manager": manager},
                )

            self.assertIsNotNone(response)
            self.assertEqual(
                service._pending_minecraft_lookup_candidates(42, 42),
                candidates,
            )

            choose_response = await service._on_editor_action(
                _editor_request(
                    action=service._action_codec.build(cmd_alias.AliasActionKind.CHOOSE_MINECRAFT_LOOKUP, page=0),
                    values=("123e4567-e89b-12d3-a456-426614174001",),
                ),
                {"names_cache": cache, "manager": manager},
            )

            self.assertIsNotNone(choose_response)
            self.assertEqual(
                cache.by_id[42].games["minecraft"],
                ("Alice_", "123e4567-e89b-12d3-a456-426614174001"),
            )

    async def test_editor_action_opens_minecraft_profile_modal(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            manager = create_autospec(App_Manager, instance=True)
            manager.apps = {}
            service = cmd_alias.AliasEditorService()
            interaction = Mock(spec=hikari.ComponentInteraction, create_modal_response=AsyncMock())

            response = await service._on_editor_action(
                _editor_request(
                    action=service._action_codec.build(cmd_alias.AliasActionKind.SET_MINECRAFT_PROFILE, page=0),
                    interaction=interaction,
                ),
                {"names_cache": cache, "manager": manager},
            )

            self.assertIsNone(response)
            interaction.create_modal_response.assert_awaited_once()

    def test_minecraft_profile_modal_id_fits_discord_limit(self) -> None:
        service = cmd_alias.AliasEditorService()
        user_id = hikari.Snowflake(123456789012345678)

        action = service._action_codec.build(cmd_alias.AliasActionKind.SET_MINECRAFT_PROFILE, page=0)
        modal_id = service._minecraft_profile_modal.build_id(action, scope_id=user_id, user_id=user_id)

        self.assertLessEqual(len(modal_id), 100)

    def test_external_lookup_modal_submits_are_deferred_ephemerally(self) -> None:
        service = cmd_alias.AliasEditorService()
        for action_kind in (cmd_alias.AliasActionKind.SET_STEAM, cmd_alias.AliasActionKind.SET_MINECRAFT_PROFILE):
            deferral = service._defer_external_lookup_modal_submit(
                _modal_request(action=service._action_codec.build(action_kind, page=0)),
                {},
            )

            self.assertIsNotNone(deferral)
            assert deferral is not None
            self.assertEqual(deferral.response_type, hikari.ResponseType.DEFERRED_MESSAGE_CREATE)
            self.assertEqual(deferral.flags, hikari.MessageFlag.EPHEMERAL)

    async def test_long_general_alias_remains_renderable_and_removable(self) -> None:
        with TemporaryDirectory() as tmp:
            cache = make_name_cache(Path(tmp) / "discord_names.json")
            alias = "x" * 1025
            cache.by_id = {42: identity.UserNames(nicknames={alias})}
            cache._rebuild_aliases()
            service = cmd_alias.AliasEditorService()

            embed, components = service._render_editor(
                locale=hikari.Locale.EN_US,
                target_user_id=42,
                actor_user_id=42,
                names_cache=cache,
                state=cmd_alias.AliasEditorState(section=cmd_alias.AliasEditorSection.ALIASES, page=0),
            )

            field = next(field for field in embed.fields if field.name.startswith("General Aliases"))
            self.assertLessEqual(len(field.value), 1024)
            options = _select_options(components, placeholder="Remove general alias")
            self.assertLessEqual(len(options[0].value), 100)

            response = await service._on_editor_action(
                _editor_request(
                    action=service._action_codec.build(cmd_alias.AliasActionKind.REMOVE_GENERAL, page=0),
                    values=(options[0].value,),
                ),
                {"names_cache": cache},
            )

            self.assertIsNotNone(response)
            self.assertEqual(cache.by_id[42].nicknames, set())


if __name__ == "__main__":
    unittest.main()
