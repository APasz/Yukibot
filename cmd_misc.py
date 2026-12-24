from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from threading import Lock
from time import time
from typing import Literal, TypedDict, TypeGuard

import aiohttp
import hikari
import lightbulb
from pydantic import JsonValue

from _async_utils import run_blocking
from _discord import Distils
from _file import atomic_write_files
from _json_data import decode_json
from _security import Access_Control
from _utils import Utilities
from currency_amounts import format_currency_amount, parse_currency_input
from currency_conversion import convert_currency
from currency_definitions import Currency
from currency_rates import CurrencyRateProvider
from standard_drinks import format_standard_drink_range, standard_drink_conversion, standard_drink_units

log = logging.getLogger(__name__)

group_misc = lightbulb.Group("misc", "Misc commands")
MAX_INLINE_LEN = 1800


class TZ_LOCS(StrEnum):
    MELBOURNE = "Australia/Melbourne"
    LONDON = "Europe/London"
    ZURICH = "Europe/Zurich"
    HELSINKI = "Europe/Helsinki"


USER_TZ = {
    375547210760454145: TZ_LOCS.MELBOURNE,
    1286408555615883275: TZ_LOCS.LONDON,
    365865021215080448: TZ_LOCS.ZURICH,
    1238890673709781017: TZ_LOCS.HELSINKI,
    966684377985732618: TZ_LOCS.LONDON,
    1340971786942025781: TZ_LOCS.MELBOURNE,
    792857784508219404: TZ_LOCS.MELBOURNE,
    1449629470615928872: TZ_LOCS.MELBOURNE,
}

COMMON_OFFSET_LOCATIONS = {
    "UTC-12:00": "Baker Island",
    "UTC-11:00": "Pago Pago",
    "UTC-10:00": "Honolulu",
    "UTC-09:30": "Marquesas",
    "UTC-09:00": "Anchorage",
    "UTC-08:00": "Los Angeles",
    "UTC-07:00": "Denver",
    "UTC-06:00": "Chicago",
    "UTC-05:00": "New York",
    "UTC-04:00": "Halifax",
    "UTC-03:30": "St Johns",
    "UTC-03:00": "Buenos Aires",
    "UTC-02:00": "South Georgia",
    "UTC-01:00": "Azores",
    "UTC+00:00": "UTC",
    "UTC+01:00": "Berlin",
    "UTC+02:00": "Cairo",
    "UTC+03:00": "Riyadh",
    "UTC+03:30": "Tehran",
    "UTC+04:00": "Dubai",
    "UTC+04:30": "Kabul",
    "UTC+05:00": "Karachi",
    "UTC+05:30": "New Delhi",
    "UTC+05:45": "Kathmandu",
    "UTC+06:00": "Dhaka",
    "UTC+06:30": "Yangon",
    "UTC+07:00": "Bangkok",
    "UTC+08:00": "Singapore",
    "UTC+08:45": "Eucla",
    "UTC+09:00": "Tokyo",
    "UTC+09:30": "Adelaide",
    "UTC+10:00": "Sydney",
    "UTC+10:30": "Lord Howe",
    "UTC+11:00": "Noumea",
    "UTC+12:00": "Auckland",
    "UTC+12:45": "Chatham",
    "UTC+13:00": "Apia",
    "UTC+14:00": "Kiritimati",
}


def _user_tz_name(user_id: hikari.Snowflakeish) -> str | None:
    tz_loc = USER_TZ.get(int(user_id))
    return str(tz_loc) if tz_loc else None


def _fixed_timezone_choices() -> dict[str, str]:
    choices = {"+00:00": "UTC"}
    for minutes in Utilities.FIXED_TIMEZONE_MINUTES:
        value = Utilities.timezone_offset_label(minutes)
        location = COMMON_OFFSET_LOCATIONS.get(value, "")
        choices[f"{value.removeprefix('UTC')} {location}".rstrip()] = value
    return choices


_FIXED_TIMEZONE_CHOICES = _fixed_timezone_choices()


async def ac_timezones(ctx: lightbulb.AutocompleteContext[str]) -> None:
    choices: dict[str, str] = {}
    user_tz = _user_tz_name(ctx.interaction.user.id)
    special = sorted(set(USER_TZ.values()), key=lambda name: (name != user_tz, name))
    # Named zones follow daylight saving, so only fixed offsets can be precomputed.
    now = datetime.now(timezone.utc)
    for name in special:
        zone = Utilities.parse_timezone(name)
        if zone is None:
            continue
        label = Utilities.utc_offset_text(now.astimezone(zone))
        city = name.rsplit("/", 1)[-1].replace("_", " ")
        choices[f"{label} {city}"] = str(name)
    choices.update(_FIXED_TIMEZONE_CHOICES)

    await Distils.ac_focused(ctx, choices.items())


@group_misc.register
class CMD_MiscCurrency(
    lightbulb.SlashCommand,
    name="currency",
    description="Convert currency, e.g. 10aud",
    hooks=[lightbulb.prefab.sliding_window(len(Currency) * 2, 1, "global")],
):
    value = lightbulb.string("value", "Amount and currency '10AUD' 'AUD 10' '10+20%aud' 'Aud 10-3'")
    to = lightbulb.string(
        "to",
        "Currency to convert to",
        choices=[lightbulb.Choice(c.name, c.name) for c in Currency],
        default=None,
    )

    backup = lightbulb.boolean(
        "backup", "Allow one shared backup quote for a specific target if rates are stale or missing", default=False,
    )

    @lightbulb.invoke
    async def invoke(self, ctx: lightbulb.Context, acl: Access_Control) -> None:
        await acl.perm_check(ctx.user.id, acl.LvL.guest)
        await ctx.defer()
        log.info("Misc.Currency: %s", ctx.user.display_name)

        try:
            src, parsed = parse_currency_input(self.value)
            dst = Currency(self.to.upper()) if self.to else None
            batch = await convert_currency(amount=parsed.amount, src=src, dst=dst, use_backup=self.backup)
        except (ValueError, RuntimeError) as error:
            await ctx.respond(str(error))
            return
        if batch is None:
            await ctx.respond(
                "Reference rates are unavailable. Choose a target and enable `backup` to request a shared quote."
            )
            return
        expression = f" ({parsed.expression})" if parsed.expression else ""
        lines = [f"**{format_currency_amount(parsed.amount)} {src.name}**{expression} converts to:"]
        lines.extend(
            f"{target.name}: {format_currency_amount(amount)}"
            for target, amount in batch.amounts.items()
            if dst is not None or target is not src
        )
        if batch.is_stale:
            lines.append(f"⚠ {batch.summary}")
        elif batch.provider is CurrencyRateProvider.EXCHANGE_RATE_HOST:
            lines.append(batch.summary)
        message = "\n".join(lines)
        if len(message) > MAX_INLINE_LEN:
            await ctx.respond(lines[0], attachment=hikari.Bytes(message.encode(), "currency.txt"))
        else:
            await ctx.respond(message)


@group_misc.register
class CMD_STDDrink(
    lightbulb.SlashCommand,
    name="standard_drink",
    description="Convert between standard drinks",
):
    value = lightbulb.number("value", "Value")
    from_unit = lightbulb.string(
        "from",
        "unit to convert from",
        choices=lightbulb.utils.to_choices(standard_drink_units(include_unavailable=False)),
    )
    to_unit = lightbulb.string(
        "to",
        "unit to convert to",
        choices=lightbulb.utils.to_choices(standard_drink_units(include_unavailable=False)),
    )

    @lightbulb.invoke
    async def invoke(self, ctx: lightbulb.Context, acl: Access_Control) -> None:
        await acl.perm_check(ctx.user.id, acl.LvL.guest)
        log.info(f"Misc.STDDrink; value={self.value} {self.from_unit} > {self.to_unit}: {ctx.user.display_name}")

        conversion = standard_drink_conversion(
            amount=self.value,
            from_unit=self.from_unit,
            to_unit=self.to_unit,
        )
        result = format_standard_drink_range(conversion.converted_amount)

        await ctx.respond(f"{self.from_unit} {self.value} converts to {self.to_unit} {result}")


@group_misc.register
class CMD_MiscPFP(
    lightbulb.SlashCommand,
    name="pfp",
    description="Show your profile picture or another user's",
):
    user = lightbulb.user("user", "Optional target user", default=None)

    @lightbulb.invoke
    async def invoke(self, ctx: lightbulb.Context, acl: Access_Control) -> None:
        await acl.perm_check(ctx.user.id, acl.LvL.guest)
        await ctx.defer()
        log.info(f"Misc.PFP: {ctx.user.display_name} > {self.user}")

        target = self.user or ctx.member or ctx.user
        if isinstance(target, hikari.Member):
            avatar_url = target.make_guild_avatar_url()
        else:
            avatar_url = target.make_avatar_url()
        if not avatar_url:
            avatar_url = target.display_avatar_url
        filename = f"avatar_{target.id}.{avatar_url.extension}"

        async with aiohttp.ClientSession() as session:
            async with session.get(str(avatar_url)) as resp:
                resp.raise_for_status()
                avatar_bytes = await resp.read()

        await ctx.respond(target.display_name, attachment=hikari.Bytes(avatar_bytes, filename))


MAX_ITEMS = 10_000
EMBED_MAX_FIELDS = 25
EMBED_MAX_TOTAL = 6000
EMBED_FIELD_NAME_LIMIT = 256
EMBED_FIELD_VALUE_LIMIT = 1024
EMBEDS_MAX_PER_MESSAGE = 10
RANLIST_STORE_ROOT = Path("data/ranlists")
_STORE_WRITE_LOCK = Lock()


@dataclass(frozen=True, slots=True)
class Item:
    """Keep a stable comparison key separate from the original output value."""

    key: str
    payload: str | list[JsonValue] | dict[str, JsonValue]
    weight: float = 1.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.weight) or self.weight <= 0:
            raise ValueError(f"Weight for '{self.key}' must be a positive finite number")

    @property
    def is_json(self) -> bool:
        return not isinstance(self.payload, str)


def _weight(name: str, value: JsonValue) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"Weight for '{name}' must be numeric")
    try:
        return float(value)
    except (ValueError, OverflowError) as error:
        raise ValueError(f"Weight for '{name}' must be numeric") from error


def _serialise_items(items: Sequence[Item]) -> list[JsonValue]:
    # Older readers need is_json even though the payload determines the format.
    return [
        {"key": item.key, "payload": item.payload, "weight": item.weight, "is_json": item.is_json}
        for item in items
    ]


def _deserialise_items(raw: JsonValue) -> list[Item]:
    if not isinstance(raw, list):
        raise ValueError("Saved list must contain an array of items")
    items: list[Item] = []
    for position, row in enumerate(raw, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"Invalid saved item at position {position}")
        key, payload = row.get("key"), row.get("payload")
        if not isinstance(key, str) or not isinstance(payload, (str, list, dict)):
            raise ValueError(f"Invalid saved item at position {position}")
        items.append(Item(key, payload, _weight(key, row.get("weight", 1.0))))
    return items


def _split_inline_list(text: str) -> list[str]:
    text = text.strip()
    if "\n" in text or "\r" in text:
        parts = text.splitlines()
    elif any(separator in text for separator in ",;|"):
        parts = re.split(r"[,;|]", text)
    else:
        return text.split()
    return [name for part in parts if (name := part.strip())]


def _items_from_txt(data: str) -> list[Item]:
    return [Item(name, name) for name in _split_inline_list(data)]


def _weighted_items(pairs: Iterable[tuple[str, JsonValue]]) -> list[Item]:
    return [
        Item(name, name, _weight(name, value))
        for key, value in pairs
        if (name := key.strip())
    ]


def _weighted_pair(row: dict[str, JsonValue]) -> tuple[str, JsonValue]:
    if "item" in row:
        return str(row["item"]), row.get("weight", 1.0)
    return next(iter(row.items()))


def _is_weighted_rows(values: list[JsonValue]) -> TypeGuard[list[dict[str, JsonValue]]]:
    return all(isinstance(row, dict) and ("item" in row or len(row) == 1) for row in values)


def _items_from_json_any(data: str) -> list[Item]:
    try:
        values = decode_json(data)
    except json.JSONDecodeError as error:
        raise ValueError(f"Invalid JSON: {error}") from error

    if isinstance(values, dict):
        return _weighted_items(values.items())
    if not isinstance(values, list):
        raise ValueError("Expected a JSON list or an object mapping names to weights")

    # Only interpret weights when every row has a supported weighted shape.
    if values and _is_weighted_rows(values):
        return _weighted_items(_weighted_pair(row) for row in values)

    items: list[Item] = []
    for value in values:
        if isinstance(value, str):
            if name := value.strip():
                items.append(Item(name, name))
        elif isinstance(value, (dict, list)):
            key = json.dumps(value, sort_keys=True, separators=(",", ":"))
            items.append(Item(key, value))
        else:
            raise ValueError(f"Unsupported JSON item type in list: {type(value).__name__}")
    return items


def _weighted_shuffle(items: Sequence[Item]) -> list[Item]:
    if all(item.weight == 1.0 for item in items):
        shuffled = list(items)
        random.shuffle(shuffled)
        return shuffled
    # Independent exponential draws give a weighted permutation without replacement.
    return sorted(items, key=lambda item: random.expovariate(item.weight))


class _Wagon(TypedDict):
    ID: str
    Class: str
    Operator: str


def _is_wagon(value: JsonValue) -> TypeGuard[_Wagon]:
    return (
        isinstance(value, dict)
        and value.keys() == _Wagon.__required_keys__
        and all(isinstance(field, str) and field.strip() for field in value.values())
    )


def _dedupe(items: Iterable[Item]) -> list[Item]:
    unique: dict[str, Item] = {}
    for item in items:
        unique.setdefault(item.key, item)
    return list(unique.values())


def _build_wagon_embeds(items: Sequence[Item]) -> list[hikari.Embed] | None:
    """Use the JSON attachment if any field or the entire message would overflow."""
    embeds: list[hikari.Embed] = []
    seen: set[str] = set()
    total = 0
    for item in items:
        wagon = item.payload
        if not _is_wagon(wagon):
            return None
        name = wagon["ID"].strip()
        if name in seen:
            continue
        if len(seen) % EMBED_MAX_FIELDS == 0:
            if len(embeds) == EMBEDS_MAX_PER_MESSAGE:
                return None
            title = "Randomised Wagons"
            embeds.append(hikari.Embed(title=title))
            total += len(title)
        seen.add(name)
        value = f"Class: {wagon['Class']}\nOperator: {wagon['Operator']}"
        total += len(name) + len(value)
        if len(name) > EMBED_FIELD_NAME_LIMIT or len(value) > EMBED_FIELD_VALUE_LIMIT or total > EMBED_MAX_TOTAL:
            return None
        embeds[-1].add_field(name=name, value=value, inline=False)
    return embeds or None


type _ListOutput = (
    tuple[str, None, None, None]
    | tuple[None, bytes, Literal["application/json"], None]
    | tuple[None, None, None, list[hikari.Embed]]
)


def _format_output(items: Sequence[Item]) -> _ListOutput:
    if not any(item.is_json for item in items):
        return "\n".join(str(item.payload) for item in items), None, None, None
    if embeds := _build_wagon_embeds(items):
        return None, None, None, embeds
    data = json.dumps([item.payload for item in items], ensure_ascii=False, indent=4)
    return None, data.encode(), "application/json", None


type _Store = dict[str, dict[str, JsonValue]]
type _Scope = Literal["guild", "user"]


@dataclass(frozen=True, slots=True)
class _GuildTarget:
    guild_id: int
    name: str
    guild_name: str


def _store_path_for_user(user_id: hikari.Snowflakeish) -> Path:
    return RANLIST_STORE_ROOT / f"user_{user_id}.json"


def _store_path_for_guild(guild_id: hikari.Snowflakeish) -> Path:
    return RANLIST_STORE_ROOT / f"guild_{guild_id}.json"


def _load_store_path(path: Path) -> _Store:
    """Leave item payloads untouched until the user selects a list."""
    try:
        data = decode_json(path.read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Saved lists must be a JSON object")
    store: _Store = {}
    for name, entry in data.items():
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid saved list '{name}'")
        store[name] = entry
    return store


def _link_target(entry: dict[str, JsonValue]) -> _GuildTarget | None:
    kind = entry.get("type", "local")
    if kind == "local":
        return None
    if kind != "link":
        raise ValueError(f"Unknown saved list type: {kind}")
    target = entry.get("target")
    if not isinstance(target, dict):
        raise ValueError("Saved link is missing its target")
    guild_id, name = target.get("guild_id"), target.get("name")
    if not isinstance(guild_id, (str, int)) or not str(guild_id).isdecimal() or not isinstance(name, str):
        raise ValueError("Invalid saved link target")
    guild_name = target.get("guild_name")
    label = guild_name if isinstance(guild_name, str) and guild_name else str(guild_id)
    return _GuildTarget(int(guild_id), name, label)


def _store_bytes(store: _Store) -> bytes:
    return json.dumps(store, ensure_ascii=False, indent=4).encode()


def _store_list(
    user_id: int, username: str, guild_id: int | None, guild_name: str, name: str, items: Sequence[Item]
) -> None:
    saved_at = int(time())
    entry: dict[str, JsonValue] = {
        "items": _serialise_items(items),
        "meta": {
            "author_id": str(user_id) if guild_id is not None else user_id,
            "author_tag": username,
            "saved_at": saved_at,
            "count": len(items),
        },
    }
    user_path = _store_path_for_user(user_id)
    # Hold one lock across both read-modify-write operations, including linked DM saves.
    with _STORE_WRITE_LOCK:
        user = _load_store_path(user_path)
        writes: dict[Path, bytes] = {}
        if guild_id is not None:
            target = _GuildTarget(guild_id, name, guild_name)
        else:
            target = _link_target(user[name]) if name in user else None

        if target is None:
            entry["type"] = "local"
            user[name] = entry
            writes[user_path] = _store_bytes(user)
        else:
            guild_path = _store_path_for_guild(target.guild_id)
            guild = _load_store_path(guild_path)
            guild[target.name] = entry
            writes[guild_path] = _store_bytes(guild)
            if guild_id is not None:
                user[name] = {
                    "type": "link",
                    "target": {"guild_id": guild_id, "guild_name": guild_name, "name": name},
                    "meta": {"created_by": user_id, "created_at": saved_at},
                }
                writes[user_path] = _store_bytes(user)

        RANLIST_STORE_ROOT.mkdir(parents=True, exist_ok=True)
        atomic_write_files(writes)


async def _save_set(ctx: lightbulb.Context, name: str, items: list[Item]) -> None:
    guild = ctx.interaction.get_guild() if ctx.guild_id is not None else None
    await run_blocking(
        _store_list, ctx.user.id, ctx.user.username, ctx.guild_id, guild.name if guild else "", name, items
    )


def _encode_selector(scope: _Scope, name: str) -> str:
    return f"{'g' if scope == 'guild' else 'u'}:{name}"


def _decode_selector(value: str) -> tuple[_Scope, str] | None:
    prefix, _, name = value.partition(":")
    if name and prefix in ("g", "u"):
        return ("guild" if prefix == "g" else "user", name)
    return None


def _autocomplete_targets(user_id: hikari.Snowflakeish) -> dict[str, _GuildTarget | None]:
    targets: dict[str, _GuildTarget | None] = {}
    for name, entry in _load_store_path(_store_path_for_user(user_id)).items():
        try:
            targets[name] = _link_target(entry)
        except ValueError as error:
            log.warning("Skipping invalid random list link for user %s: %s", user_id, error)
    return targets


async def _ac_pairs_for_dm(user_id: hikari.Snowflakeish) -> dict[str, str]:
    user = await run_blocking(_autocomplete_targets, user_id)
    pairs: dict[str, str] = {}
    for name, target in sorted(user.items()):
        label = f"🔗 • {name} [{target.guild_name}]" if target else f"🔒 • {name}"
        pairs[label] = _encode_selector("user", name)
    return pairs


async def _ac_pairs_for_guild(user_id: hikari.Snowflakeish, guild_id: hikari.Snowflakeish) -> dict[str, str]:
    user, guild = await asyncio.gather(
        run_blocking(_autocomplete_targets, user_id),
        run_blocking(_load_store_path, _store_path_for_guild(guild_id)),
    )
    pairs: dict[str, str] = {}
    for name in sorted(guild.keys() | user.keys()):
        target = user.get(name)
        if name in guild:
            conflict = name in user and target is None
            pairs[f"👥 • {name}" if conflict else name] = _encode_selector("guild", name)
        if name not in user or (target and target.guild_id == guild_id and target.name == name):
            continue
        label = name
        if name in guild:
            label = f"{name} (linked)" if target else f"🔒 • {name}"
        pairs[label] = _encode_selector("user", name)
    return pairs


async def ac_use_saved(ctx: lightbulb.AutocompleteContext[str]) -> None:
    uid = ctx.interaction.user.id
    gid = ctx.interaction.guild_id
    pairs = await _ac_pairs_for_guild(uid, gid) if gid is not None else await _ac_pairs_for_dm(uid)
    await Distils.ac_focused(ctx, pairs.items())


def _load_items(user_id: int, guild_id: int | None, value: str) -> list[Item]:
    """Legacy unscoped selectors prefer the current guild over the private store."""
    selector = _decode_selector(value)
    scope, name = selector if selector else (None, value)
    if scope == "guild" and guild_id is None:
        raise KeyError("Guild-scoped list selected outside a guild")
    if guild_id is not None and scope != "user":
        guild = _load_store_path(_store_path_for_guild(guild_id))
        if name in guild:
            return _deserialise_items(guild[name].get("items"))
        if scope == "guild":
            raise KeyError(f"No guild list named '{name}'")

    entry = _load_store_path(_store_path_for_user(user_id)).get(name)
    if entry is None:
        kind = "private" if scope == "user" else "saved"
        raise KeyError(f"No {kind} list named '{name}'")
    if target := _link_target(entry):
        entry = _load_store_path(_store_path_for_guild(target.guild_id)).get(target.name)
        if entry is None:
            raise KeyError(f"Linked guild set '{target.name}' no longer exists")
    return _deserialise_items(entry.get("items"))


async def _resolve_saved(ctx: lightbulb.Context, value: str) -> list[Item]:
    return await run_blocking(_load_items, ctx.user.id, ctx.guild_id, value)


@group_misc.register
class CMD_RanList(
    lightbulb.SlashCommand,
    name="randomise_list",
    description="Randomise a list (no duplicates). TXT/JSON supported, with optional weights",
):
    list_str = lightbulb.string(
        "list",
        "Inline list. Newlines preferred; commas/semicolons/pipes also work",
        default=None,
    )
    list_file = lightbulb.attachment(
        "list_file",
        "TXT (newline-separated) or JSON (list[str], {name:weight}, list[{'item','weight'}], list[dict])",
        default=None,
    )
    use_saved = lightbulb.string(
        "use_saved",
        "Use a previously saved list by name",
        default=None,
        autocomplete=ac_use_saved,
    )
    save_as = lightbulb.string(
        "save_as",
        "After parsing/deduping, save this list under a name",
        default=None,
    )

    @lightbulb.invoke
    async def invoke(self, ctx: lightbulb.Context, acl: Access_Control) -> None:
        await acl.perm_check(ctx.user.id, acl.LvL.guest)
        log.info(
            "Misc.RanList; list_str=%r file=%r use_saved=%r (parsed=%r) save_as=%r user=%s",
            self.list_str,
            getattr(self.list_file, "filename", None),
            self.use_saved,
            _decode_selector(self.use_saved) if self.use_saved else None,
            self.save_as,
            ctx.user.display_name,
        )

        items: list[Item] = []

        if self.use_saved:
            try:
                items = await _resolve_saved(ctx, self.use_saved)
            except KeyError as e:
                await ctx.respond(str(e), flags=hikari.MessageFlag.EPHEMERAL)
                return
            except Exception as e:
                await ctx.respond(f"Failed to load saved list: {e}", flags=hikari.MessageFlag.EPHEMERAL)
                return
        else:
            if self.list_str:
                items.extend(_items_from_txt(self.list_str))

            if self.list_file:
                try:
                    raw = await self.list_file.read()
                except Exception as e:
                    await ctx.respond(f"Could not read attachment: {e}", flags=hikari.MessageFlag.EPHEMERAL)
                    return

                data = raw.decode("utf-8", errors="replace")
                ext = (self.list_file.extension or "").lower()

                try:
                    if ext == "txt" or not ext:
                        items.extend(_items_from_txt(data))
                    elif ext == "json":
                        items.extend(_items_from_json_any(data))
                    else:
                        await ctx.respond(
                            f"Unsupported file extension: .{ext}. Use .txt or .json",
                            flags=hikari.MessageFlag.EPHEMERAL,
                        )
                        return
                except ValueError as ve:
                    await ctx.respond(f"Input error: {ve}", flags=hikari.MessageFlag.EPHEMERAL)
                    return

        items = _dedupe(items)
        if not items:
            await ctx.respond("No items found.", flags=hikari.MessageFlag.EPHEMERAL)
            return

        if len(items) > MAX_ITEMS:
            await ctx.respond(
                f"Too many items ({len(items)}). Hard cap is {MAX_ITEMS}.", flags=hikari.MessageFlag.EPHEMERAL
            )
            return

        if self.save_as:
            name = self.save_as.strip()
            if not name:
                await ctx.respond("Save name cannot be empty.", flags=hikari.MessageFlag.EPHEMERAL)
                return
            try:
                await _save_set(ctx, name, items)
            except (OSError, ValueError):
                log.exception("Could not save random list")
                await ctx.respond("Could not save the list.", flags=hikari.MessageFlag.EPHEMERAL)
                return

        shuffled = _weighted_shuffle(items)
        text, blob, _, embeds = _format_output(shuffled)
        count = sum(len(embed.fields) for embed in embeds) if embeds else len(shuffled)
        preface = f"Randomised {count} unique item(s):"

        if embeds is not None:
            await ctx.respond(preface, embeds=embeds)
            return

        if blob is not None:
            await ctx.respond(preface, attachment=hikari.Bytes(blob, "randomised_list.json"))
            return

        out_text = text or ""
        if len(preface) + 1 + len(out_text) <= MAX_INLINE_LEN:
            await ctx.respond(f"{preface}\n```\n{out_text}\n```")
        else:
            await ctx.respond(preface, attachment=hikari.Bytes(out_text.encode(), "randomised_list.txt"))


@group_misc.register
class CMD_TimeFormat(
    lightbulb.SlashCommand,
    name="time",
    description="Generate a timestamp label",
):
    formats = dict(Utilities.DISCORD_TIMESTAMP_FORMATS)
    rounds = Utilities.TIMESTAMP_ROUNDING_UNITS

    time = lightbulb.string(
        "time",
        "Relative, epoch, ISO, DMY, or zone time+date (e.g. 2h, 07/02/26 01:00)",
        min_length=1,
        max_length=96,
    )
    zone = lightbulb.string(
        "timezone",
        "Timezone for inputs without tz. Supports UTC offsets or IANA names (e.g. Europe/London)",
        autocomplete=ac_timezones,
        default=None,
    )
    output = lightbulb.string(
        "format",
        "Which format to use",
        choices=[lightbulb.Choice(name, val) for name, val in formats.items()],
        default=formats["Short Date / Short Time"],
    )
    rounding = lightbulb.string(
        "round",
        "Round to closest Year, Month, Week, Day, Hour, Minute, or Second",
        choices=lightbulb.utils.to_choices(rounds),
        default="S",
    )

    @lightbulb.invoke
    async def invoke(self, ctx: lightbulb.Context, acl: Access_Control, utils: Utilities) -> None:
        await acl.perm_check(ctx.user.id, acl.LvL.guest)
        log.info(
            "Misc.TimeFormat; time=%s tz=%s round=%s fmt=%s user=%s",
            self.time,
            self.zone,
            self.rounding,
            self.output,
            ctx.user.display_name,
        )

        zone_raw = self.zone or _user_tz_name(ctx.user.id) or "UTC"
        tz = utils.parse_timezone(zone_raw)
        if tz is None:
            raise ValueError(f"Unknown timezone: {zone_raw}")

        ts = utils.parse_time(self.time, tz=tz)
        if ts is None:
            raise ValueError("Unknown time input")

        rounded = utils.round_wallclock(ts, self.rounding)
        rounded_utc = rounded.astimezone(timezone.utc)
        epoch = int(rounded_utc.timestamp())
        txt = self.output.format(epoch)
        await ctx.respond(txt)


# AiviA APasz
