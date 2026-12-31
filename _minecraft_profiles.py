"""Resolve Minecraft Java usernames for account links and server access."""

from dataclasses import dataclass
from uuid import UUID

import aiohttp

from _json_data import decode_json

_BATCH_SIZE = 10


@dataclass(frozen=True, slots=True)
class MinecraftLookupCandidate:
    name: str
    uuid: str


async def lookup_minecraft_profiles(*names: str) -> tuple[MinecraftLookupCandidate, ...]:
    queries = [name.strip() for name in names]
    if not queries or not all(queries):
        raise ValueError("Minecraft profile name must not be empty.")

    candidates: list[MinecraftLookupCandidate] = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
        for index in range(0, len(queries), _BATCH_SIZE):
            async with session.post(
                "https://api.mojang.com/profiles/minecraft", json=queries[index:index + _BATCH_SIZE],
            ) as response:
                response.raise_for_status()
                payload = decode_json(await response.read())
            if not isinstance(payload, list):
                raise ValueError("Minecraft profile lookup returned an invalid response.")
            for item in payload:
                if not isinstance(item, dict):
                    continue
                name, identifier = item.get("name"), item.get("id")
                if not isinstance(name, str) or not name.strip() or not isinstance(identifier, str):
                    continue
                try:
                    uuid = UUID(identifier)
                except ValueError:
                    continue
                candidates.append(MinecraftLookupCandidate(name.strip(), str(uuid)))
    return tuple(candidates)
