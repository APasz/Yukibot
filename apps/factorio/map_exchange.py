"""Factorio owns exchange decoding. Keep it off an idle server and out of live save directories."""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue, StrictStr, TypeAdapter

from _async_utils import run_blocking_owned
from apps._config_models import MAX_CONFIG_FILE_BYTES
from apps._config_syntax import settings_json_object
from apps._generation_models import ExchangeText
from .releases import _factorio_platform_build, factorio_base_version, factorio_version_text, run_factorio_command

_MAX_OUTPUT_BYTES = 2 * MAX_CONFIG_FILE_BYTES
_PARSER_TIMEOUT = 60
_PARSER_OUTPUT = "settings.json"
_CHUNK_TILES = 32
_BRIDGE_COMMANDS = TypeAdapter(frozenset[StrictStr])
type ExchangeCommand = Literal["map-exchange", "parse-map-exchange"]


class MapExchangeConsentRequired(RuntimeError):
    """The next operation would run console Lua on the active save."""


@dataclass(frozen=True, slots=True)
class FactorioMapExchangeData:
    map_gen_settings: dict[str, JsonValue]
    map_settings: dict[str, JsonValue]

    @classmethod
    def from_payload(cls, payload: dict[str, JsonValue]) -> "FactorioMapExchangeData":
        generation = payload.get("map_gen_settings")
        world = payload.get("map_settings")
        if not isinstance(generation, dict) or not isinstance(world, dict):
            raise ValueError("Factorio map exchange output must include both map settings objects.")
        return cls(generation, world)


class MapSnapshot(BaseModel):
    """Both fields come from one game exchange. Older bridges only sent the Nauvis string."""

    model_config = ConfigDict(frozen=True)
    map_exchange_string: ExchangeText
    exchange_settings: FactorioMapExchangeData | None = None


def exchange_object(response: str) -> dict[str, JsonValue]:
    if len(response.encode("utf-8")) > _MAX_OUTPUT_BYTES:
        raise ValueError("Factorio map exchange output exceeds the editor size limit.")
    try:
        return settings_json_object(response)
    except (ValueError, RecursionError):
        raise ValueError("Factorio rejected the map exchange request.") from None


def bridge_result(response: str | None, command: ExchangeCommand | Literal["capabilities"]) -> dict[str, JsonValue]:
    if not response:
        raise RuntimeError("No response from Yuki Bridge.")
    payload = exchange_object(response)
    if payload.get("kind") != "command_result" or payload.get("command") != command:
        raise ValueError("Unexpected Yuki Bridge response.")
    result = payload.get("result")
    if payload.get("ok") is not True or not isinstance(result, dict):
        raise ValueError("Yuki Bridge rejected the map exchange request.")
    return result


def bridge_commands(response: str | None) -> frozenset[str]:
    if response and response.startswith("Usage: /yuki "):
        # Only the known legacy usage reply indicates a bridge predating capabilities.
        return frozenset()
    return _BRIDGE_COMMANDS.validate_python(bridge_result(response, "capabilities").get("commands"))


def _parser_installation(directory: Path) -> tuple[Path, str] | None:
    try:
        binary = directory / _factorio_platform_build().binary_path
    except ValueError:
        return None
    if not binary.is_file() or not os.access(binary, os.X_OK):
        return None
    version = factorio_base_version(directory)
    if not version or len(version) < 2:
        return None
    return binary, factorio_version_text(version[:2])


def offline_parser_available(directory: Path) -> bool:
    return _parser_installation(directory) is not None


def _prepare_parser(directory: Path, scratch: Path, text: str) -> list[str]:
    installation = _parser_installation(directory)
    if installation is None:
        raise RuntimeError("Offline parsing requires an executable Factorio installation and base data.")
    binary, version = installation
    config_path = scratch / "config.ini"
    config_path.write_text(
        "; version=13\n[path]\nread-data=__PATH__executable__/../../data\n"
        f"write-data={scratch}\n[other]\nenable-crash-log-uploading=false\n",
        encoding="utf-8",
    )
    mods = scratch / "mods"
    parser = mods / "yukibot-parser_1.0.0"
    parser.mkdir(parents=True)
    (parser / "info.json").write_text(json.dumps({
        "name": "yukibot-parser", "version": "1.0.0", "title": "Yukibot exchange parser",
        "author": "Yukibot", "factorio_version": version,
    }), encoding="utf-8")
    # Decode only the supplied string. Never load the instance's mods, saves or server settings.
    (parser / "control.lua").write_text(
        "script.on_init(function()\n"
        f"  local ok, settings = pcall(helpers.parse_map_exchange_string, {json.dumps(text)})\n"
        f"  helpers.write_file('{_PARSER_OUTPUT}', ok and helpers.table_to_json(settings) or '{{}}', false)\n"
        "end)\n",
        encoding="utf-8",
    )
    # Only the mod's on_init matters. A single chunk avoids generating a full starting area.
    terrain = scratch / "terrain.json"
    terrain.write_text(json.dumps({"width": _CHUNK_TILES, "height": _CHUNK_TILES, "seed": 1}), encoding="utf-8")
    return [
        str(binary), "--config", str(config_path), "--mod-directory", str(mods),
        "--create", str(scratch / "parse.zip"), "--map-gen-settings", str(terrain),
    ]


def _read_parser_output(directory: Path) -> FactorioMapExchangeData:
    with (directory / "script-output" / _PARSER_OUTPUT).open("rb") as stream:
        raw = stream.read(_MAX_OUTPUT_BYTES + 1)
    if len(raw) > _MAX_OUTPUT_BYTES:
        raise ValueError("Factorio map exchange output exceeds the editor size limit.")
    payload = settings_json_object(raw.decode("utf-8"))
    if not payload:
        raise ValueError("Factorio rejected the map exchange string.")
    return FactorioMapExchangeData.from_payload(payload)


async def parse_offline(directory: Path, text: str) -> FactorioMapExchangeData:
    """Use a private, time-limited --create process. Cancellation waits for the process before cleanup."""
    with tempfile.TemporaryDirectory(prefix="yukibot-factorio-") as temporary:
        scratch = Path(temporary)
        command = await run_blocking_owned(_prepare_parser, directory.absolute(), scratch, text)
        try:
            await run_factorio_command(command, directory=scratch, timeout=_PARSER_TIMEOUT)
            return await run_blocking_owned(_read_parser_output, scratch)
        except (RuntimeError, OSError):
            raise RuntimeError("Offline exchange parsing failed. Check the Factorio installation.") from None
