"""The live 7D2D sandbox dump and the separately configured server code."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from _security import Power_Level
from apps._config import AppVersion
from apps._sandbox_models import SevenDaysSandboxOption, SevenDaysSandboxOptionsSnapshot

SANDBOX_OPTIONS_PATH = Path(".yukibot/sandbox_options.json")
SANDBOX_MIN_VERSION = AppVersion(main="3.0", build=259)
SANDBOX_CODE_KEY: Final = "SandboxCode"
SANDBOX_ACTION: Final = "getsandboxoptions"
SANDBOX_REFRESH_LEVEL = Power_Level.user
SANDBOX_COMMANDS = (SANDBOX_ACTION, "gettime")

_CODE = re.compile(r"Sandbox Code:\s*(?P<code>\S*)", re.IGNORECASE)
_HEADER = re.compile(r"Sandbox Options:", re.IGNORECASE)
_SECTION = re.compile(r"\*\*\*(?P<section>[^*]+)\*\*\*")
_OPTION_PREFIX = re.compile(r"Option(?:\s+|$)", re.IGNORECASE)
_OPTION = re.compile(
    r"(?P<key>[^:]+):\s*"
    r"(?P<value_index>-?\d+)/(?P<value_label>.*?)\s+"
    r"\(default:\s*(?P<default_index>-?\d+)/(?P<default_label>.*?)\)",
    re.IGNORECASE,
)


def supports_sandbox(version: AppVersion | None) -> bool:
    return version is not None and version.is_at_least(SANDBOX_MIN_VERSION)


class SandboxDump:
    """Accumulate console replies until the paired gettime response closes the dump."""

    def __init__(self) -> None:
        self._code: str | None = None
        self._section: str | None = None
        self._options: list[SevenDaysSandboxOption] | None = None

    @property
    def active(self) -> bool:
        return self._code is not None or self._options is not None

    def reset(self) -> None:
        self._code = None
        self._section = None
        self._options = None

    def consume(self, line: str) -> None:
        if match := _CODE.fullmatch(line):
            self.reset()
            self._code = match["code"]
        elif _HEADER.fullmatch(line):
            if self._options is not None:
                self._code = None
            self._section = None
            self._options = []
        elif line == "- Invalid code -" and self.active:
            raise ValueError("7D2D rejected the sandbox code.")
        elif self._options is None:
            return
        elif line.startswith("***"):
            match = _SECTION.fullmatch(line)
            if match is None or not (section := match["section"].strip()):
                raise ValueError("Malformed 7D2D sandbox section.")
            self._section = section.title()
        elif prefix := _OPTION_PREFIX.match(line):
            match = _OPTION.fullmatch(line, prefix.end())
            if match is None:
                raise ValueError("Malformed 7D2D sandbox option.")
            self._options.append(SevenDaysSandboxOption(
                section=self._section or "Uncategorised",
                key=match["key"],
                value_index=int(match["value_index"]),
                value_label=match["value_label"],
                default_index=int(match["default_index"]),
                default_label=match["default_label"],
            ))

    def finish(self, version: AppVersion | None) -> SevenDaysSandboxOptionsSnapshot:
        if self._options is None:
            raise ValueError("Missing 7D2D sandbox options header.")
        snapshot = SevenDaysSandboxOptionsSnapshot(
            schema_version=1,
            generated_at=datetime.now(UTC),
            sandbox_code=self._code,
            app_version=version.display_value if version is not None else None,
            options=tuple(self._options),
        )
        self.reset()
        return snapshot
