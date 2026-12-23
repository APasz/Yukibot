"""Validate syntax without rewriting the author's text or echoing it in diagnostics."""

import configparser
import json
import math
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from enum import StrEnum
from pathlib import Path
from typing import Never, assert_never, cast

import yaml
from pydantic import JsonValue

import config

from ._java_properties import parse_properties


_compose_yaml = cast(Callable[[str, type[yaml.SafeLoader]], Iterator[yaml.Node]], yaml.compose_all)


class ConfigSyntax(StrEnum):
    TEXT = "text"
    JSON = "json"
    TOML = "toml"
    XML = "xml"
    YAML = "yaml"
    INI = "ini"
    PROPERTIES = "properties"


_SYNTAX_BY_SUFFIX = {f".{syntax.value}": syntax for syntax in ConfigSyntax if syntax is not ConfigSyntax.TEXT}
_SYNTAX_BY_SUFFIX[".yml"] = ConfigSyntax.YAML


def config_syntax(path: Path) -> ConfigSyntax:
    return _SYNTAX_BY_SUFFIX.get(path.suffix.casefold(), ConfigSyntax.TEXT)


def _reject_constant(_: str) -> Never:
    raise ValueError("JSON requires finite numeric literals.")


def _settings_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("The structured editor cannot represent this JSON number.")
    return value


def _unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("The structured editor cannot preserve duplicate JSON keys.")
    return result


def settings_json_object(source: str) -> dict[str, JsonValue]:
    """Reject objects that would lose entries or fail UTF-8 JSON transport on a structured save."""
    value = cast(JsonValue, json.loads(
        source, object_pairs_hook=_unique_object, parse_constant=_reject_constant, parse_float=_settings_float,
    ))
    if not isinstance(value, dict):
        raise ValueError("Settings require a JSON object.")
    if r"\u" in source:
        # An escape can decode to an unpaired UTF-16 surrogate, even in an object key.
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    return value


def parse_config_xml(content: str) -> ET.Element[str]:
    """Parse the bytes the game will read so XML encoding declarations are honoured."""
    return ET.fromstring(content.encode(config.STR_ENCODE))


def validate_syntax(syntax: ConfigSyntax, content: str) -> None:
    try:
        match syntax:
            case ConfigSyntax.TEXT:
                return
            case ConfigSyntax.JSON:
                json.loads(content, parse_constant=_reject_constant)
            case ConfigSyntax.TOML:
                tomllib.loads(content)
            case ConfigSyntax.XML:
                parse_config_xml(content)
            case ConfigSyntax.YAML:
                # Compose the representation tree without constructing tagged objects.
                for _ in _compose_yaml(content, yaml.SafeLoader):
                    pass
            case ConfigSyntax.INI:
                configparser.ConfigParser(
                    interpolation=None, strict=False, allow_unnamed_section=True,
                ).read_string(content)
            case ConfigSyntax.PROPERTIES:
                parse_properties(content)
            case _:
                assert_never(syntax)
    except (json.JSONDecodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"Invalid {syntax.name} at line {error.lineno}, column {error.colno}.") from None
    except ET.ParseError as error:
        line, offset = error.position
        raise ValueError(f"Invalid XML at line {line}, column {offset + 1}.") from None
    except (yaml.YAMLError, configparser.Error, RecursionError, ValueError, LookupError):
        raise ValueError(f"Invalid {syntax.name} syntax.") from None
