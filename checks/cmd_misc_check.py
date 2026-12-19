"""Random-list parsing, persistence, Discord output and currency conversion."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import lightbulb
import pytest

import cmd_misc as misc
import config
from _json_data import decode_json
from _security import Access_Control
from currency_conversion import (
    CurrencyConverter,
    CurrencyRateProvider,
    CurrencyRateSnapshot,
)


@pytest.mark.parametrize(
    "source",
    [
        '{" Alice ": 2, "Bob": "1.5"}',
        '[{"item":" Alice ", "weight":2}, {"Bob":"1.5"}]',
    ],
)
def test_weighted_inputs_share_the_same_representation(source: str) -> None:
    assert misc._items_from_json_any(source) == [
        misc.Item("Alice", "Alice", 2),
        misc.Item("Bob", "Bob", 1.5),
    ]


@pytest.mark.parametrize(
    "weight", ["0", "-2", "null", "true", "[]", "1e999", '"NaN"', '"abc"']
)
@pytest.mark.parametrize(
    "template", ['{"A":%s}', '[{"item":"A","weight":%s}]', '[{"A":%s}]']
)
def test_invalid_weights_report_the_item(template: str, weight: str) -> None:
    with pytest.raises(ValueError, match="Weight for 'A'"):
        misc._items_from_json_any(template % weight)


def test_weighted_shuffle_uses_each_weight_once_without_mutating_input() -> None:
    items = misc._items_from_json_any('{"A":2,"B":3}')
    rates: list[float] = []

    def draw(rate: float) -> float:
        rates.append(rate)
        return 1 / rate

    with patch("cmd_misc.random.expovariate", draw):
        shuffled = misc._weighted_shuffle(items)
    assert rates == [2, 3]
    assert [item.key for item in shuffled] == ["B", "A"]
    assert [item.key for item in items] == ["A", "B"]


def test_mixed_items_deduplicate_objects_by_canonical_key() -> None:
    items = misc._items_from_json_any('[" A ",{"a":1,"b":2},[3],{"b":2,"a":1},"A"]')
    unique = misc._dedupe(items)
    assert [item.payload for item in unique] == ["A", {"a": 1, "b": 2}, [3]]
    assert misc._deserialise_items(misc._serialise_items(unique)) == unique


def test_wagon_output_falls_back_to_complete_json_when_embeds_would_overflow() -> None:
    wagons = [{"ID": str(i), "Class": "C", "Operator": "x" * 300} for i in range(28)]
    items = misc._items_from_json_any(json.dumps(wagons))
    _, blob, mime, embeds = misc._format_output(items)
    assert embeds is None
    assert mime == "application/json"
    assert blob is not None and decode_json(blob) == wagons


def test_wagon_embeds_preserve_order_across_pages() -> None:
    wagons = [{"ID": str(i), "Class": "C", "Operator": "O"} for i in range(26)]
    _, _, _, embeds = misc._format_output(misc._items_from_json_any(json.dumps(wagons)))
    assert embeds is not None
    assert [len(page.fields) for page in embeds] == [25, 1]
    assert [field.name for page in embeds for field in page.fields] == [
        wagon["ID"] for wagon in wagons
    ]


def test_wagon_embeds_show_each_id_once_without_changing_saved_items() -> None:
    wagons = [
        {"ID": "A", "Class": "C", "Operator": operator}
        for operator in ("First", "Second")
    ]
    items = misc._items_from_json_any(json.dumps(wagons))
    _, _, _, embeds = misc._format_output(items)
    assert embeds is not None
    assert [field.value for page in embeds for field in page.fields] == [
        "Class: C\nOperator: First"
    ]
    assert [item.payload for item in items] == wagons


def test_legacy_links_and_conflicting_private_and_guild_names(tmp_path: Path) -> None:
    with patch.object(misc, "RANLIST_STORE_ROOT", tmp_path):
        misc._store_path_for_user(1).write_text(
            '{"Unknown":{"type":"future"},"Mine":{"items":[]},'
            '"Shared":{"type":"link","target":{"guild_id":"2","name":"Shared"}}}'
        )
        misc._store_path_for_guild(2).write_text(
            '{"Mine":{"items":[]},"Shared":{"items":[]}}'
        )
        assert asyncio.run(misc._ac_pairs_for_dm(1)) == {
            "🔒 • Mine": "u:Mine",
            "🔗 • Shared [2]": "u:Shared",
        }
        assert asyncio.run(misc._ac_pairs_for_guild(1, 2)) == {
            "👥 • Mine": "g:Mine",
            "🔒 • Mine": "u:Mine",
            "Shared": "g:Shared",
        }
        with pytest.raises(ValueError, match="Unknown saved list type"):
            misc._load_items(1, None, "u:Unknown")


def test_timezone_autocomplete_refreshes_named_zones_and_keeps_fractional_offsets() -> None:
    respond = AsyncMock()
    ctx = Mock(spec=lightbulb.AutocompleteContext, respond=respond)
    ctx.interaction.user.id = 1
    ctx.focused.value = "melbourne"
    with patch.object(misc, "datetime") as clock:
        for month, offset in ((1, "+11:00"), (7, "+10:00")):
            clock.now.return_value = datetime(2026, month, 15, tzinfo=UTC)
            asyncio.run(misc.ac_timezones(ctx))
            respond.assert_awaited_with([(f"{offset} Melbourne", "Australia/Melbourne")])
    ctx.focused.value = "kathmandu"
    asyncio.run(misc.ac_timezones(ctx))
    respond.assert_awaited_with([("+05:45 Kathmandu", "UTC+05:45")])


def test_saved_autocomplete_limits_display_text_without_truncating_selectors(tmp_path: Path) -> None:
    respond = AsyncMock()
    ctx = Mock(spec=lightbulb.AutocompleteContext, respond=respond)
    ctx.interaction.user.id = 1
    ctx.interaction.guild_id = None
    ctx.focused.value = "stops"
    guild = "G" * 100
    with patch.object(misc, "RANLIST_STORE_ROOT", tmp_path):
        misc._store_list(1, "Test", 10, guild, "Stops", misc._items_from_txt("A B"))
        asyncio.run(misc.ac_use_saved(ctx))
    respond.assert_awaited_once_with([(f"🔗 • Stops [{guild}]"[:100], "u:Stops")])


def test_saved_lists_round_trip_across_scopes(tmp_path: Path) -> None:
    private = misc._items_from_txt("North Station,East Station")
    shared = misc._items_from_json_any('{"南":2,"West":1}')
    edited = misc._items_from_json_any('[{"name":"New","route":[1,2]}]')
    with patch.object(misc, "RANLIST_STORE_ROOT", tmp_path / "lists"):
        misc._store_list(1, "A", None, "", "Stops:1", private)
        misc._store_list(2, "B", 10, "Test", "Stops:1", shared)
        assert misc._load_items(1, 10, "u:Stops:1") == private
        assert misc._load_items(1, 10, "Stops:1") == shared
        assert misc._load_items(2, None, "Stops:1") == shared
        assert misc._load_items(2, 20, "u:Stops:1") == shared
        with pytest.raises(KeyError, match="outside a guild"):
            misc._load_items(1, None, "g:Stops:1")
        with pytest.raises(KeyError, match="No guild list"):
            misc._load_items(1, 20, "g:Stops:1")
        misc._store_list(2, "B", None, "", "Stops:1", edited)
        assert misc._load_items(1, 10, "g:Stops:1") == edited
        assert misc._load_items(1, None, "Stops:1") == private
        assert asyncio.run(misc._ac_pairs_for_dm(2)) == {
            "🔗 • Stops:1 [Test]": "u:Stops:1"
        }
        assert asyncio.run(misc._ac_pairs_for_guild(2, 10)) == {"Stops:1": "g:Stops:1"}


def test_link_uses_target_name_and_preserves_unrelated_metadata(tmp_path: Path) -> None:
    with patch.object(misc, "RANLIST_STORE_ROOT", tmp_path):
        misc._store_path_for_user(1).write_text(
            '{"alias":{"type":"link","target":{"name":"original","guild_id":"10"}}}'
        )
        path = misc._store_path_for_guild(10)
        path.write_text(
            '{"old":{"items":[{"key":"A","payload":"A"}],"meta":{"unknown":1}}}'
        )
        assert misc._load_items(1, 10, "old") == [misc.Item("A", "A")]
        with pytest.raises(KeyError, match="original"):
            misc._load_items(1, None, "u:alias")
        misc._store_list(1, "A", None, "", "alias", misc._items_from_txt("X Y"))
        assert misc._load_items(1, 10, "g:original") == misc._items_from_txt("X Y")
        assert misc._load_store_path(path)["old"]["meta"] == {"unknown": 1}


def test_concurrent_guild_saves_preserve_every_list_and_link(tmp_path: Path) -> None:
    def save(name: str) -> None:
        misc._store_list(1, "Test", 10, "Guild", name, misc._items_from_txt(name))

    names = [str(index) for index in range(12)]
    with (
        patch.object(misc, "RANLIST_STORE_ROOT", tmp_path),
        ThreadPoolExecutor(max_workers=4) as pool,
    ):
        list(pool.map(save, names))
        for name in names:
            assert misc._load_items(1, None, name) == [misc.Item(name, name)]


def test_malformed_guild_store_does_not_overwrite_private_list(tmp_path: Path) -> None:
    with patch.object(misc, "RANLIST_STORE_ROOT", tmp_path):
        original = misc._items_from_txt("A B")
        misc._store_list(1, "Test", None, "", "Mine", original)
        path = misc._store_path_for_guild(10)
        path.write_text("[]")
        with pytest.raises(ValueError, match="JSON object"):
            misc._store_list(
                1, "Test", 10, "Guild", "Mine", misc._items_from_txt("C D")
            )
        assert misc._load_items(1, None, "Mine") == original
        assert path.read_text() == "[]"


def _convert(to: str | None) -> AsyncMock:
    command = object.__new__(misc.CMD_MiscCurrency)
    command.value = "10AUD"
    command.to = to
    respond = AsyncMock()
    ctx = Mock(
        spec=lightbulb.Context,
        user=Mock(id=1, display_name="A"),
        defer=AsyncMock(),
        respond=respond,
    )
    acl = Mock(spec=Access_Control, perm_check=AsyncMock())
    asyncio.run(misc.CMD_MiscCurrency.invoke(command, ctx, acl))
    return respond


def test_currency_command_uses_one_snapshot_for_all_targets() -> None:
    now = datetime.now(UTC)
    rates = {currency: Decimal("1") for currency in config.SUPPORTED_CURRENCY}
    rates[config.Currency.AUD] = Decimal("2")
    snapshot = CurrencyRateSnapshot(now.date(), now, CurrencyRateProvider.ECB, rates)
    lookup = AsyncMock(return_value=snapshot)
    with patch.object(CurrencyConverter, "_rate_snapshot", lookup):
        respond = _convert(None)
    lookup.assert_awaited_once()
    lines = sorted(
        f"{currency.name}: 5.000"
        for currency in rates
        if currency != config.Currency.AUD
    )
    respond.assert_awaited_once_with("**10.000 AUD** converts to:\n" + "\n".join(lines))


def test_single_currency_does_not_request_a_batch() -> None:
    batch = AsyncMock()
    convert = AsyncMock(return_value=None)
    with (
        patch.object(CurrencyConverter, "convert_all_with_metadata", batch),
        patch.object(CurrencyConverter, "convert", convert),
    ):
        respond = _convert("USD")
    batch.assert_not_awaited()
    convert.assert_awaited_once_with(
        Decimal(10), config.Currency.AUD, config.Currency.USD
    )
    respond.assert_awaited_once_with("**10.000 AUD** converts to:\nUSD: **error**")
