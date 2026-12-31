"""Native BeamMP defaults and on-demand installer authentication."""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Final, Literal, cast

import tomli_w

from _file import atomic_create_bytes
from _json_data import is_mapping
from apps._install_types import AppInstallInput, INSTALL_PREFLIGHT_SECRET

SERVER_CONFIG: Final = "ServerConfig.toml"
RESOURCE_FOLDER: Final = "Resources"
CLIENT_RESOURCES: Final = f"{RESOURCE_FOLDER}/Client"
DEFAULT_PORT: Final = 30814
DEFAULT_MAP: Final = "/levels/gridmap_v2/info.json"
DEFAULT_MAX_PLAYERS: Final = 8
DEFAULT_MAX_CARS: Final = 1
DEFAULT_PRIVATE: Final = True
DEFAULT_ALLOW_GUESTS: Final = True


def validate_auth_key(key: str, *, preflight: bool = False) -> None:
    if not key or (key == INSTALL_PREFLIGHT_SECRET and not preflight):
        raise ValueError("Enter a BeamMP AuthKey.")
    if not key.isprintable() or any(char.isspace() for char in key):
        raise ValueError("Remove spaces and control characters from the BeamMP AuthKey.")


@dataclass(frozen=True, slots=True)
class BeamMPAuthKey:
    secret: str = field(repr=False)
    kind: ClassVar[Literal[AppInstallInput.BEAMMP_AUTH_KEY]] = AppInstallInput.BEAMMP_AUTH_KEY
    username: ClassVar[None] = None

    def __post_init__(self) -> None:
        validate_auth_key(self.secret)

    def to_inputs(self) -> dict[AppInstallInput, str]:
        return {self.kind: self.secret}


def read_beammp_credentials(directory: Path) -> tuple[BeamMPAuthKey, ...]:
    path = directory / SERVER_CONFIG
    if not path.is_file(follow_symlinks=False):
        raise ValueError("BeamMP server config must be a regular file.")
    with path.open("rb") as source:
        config = cast(Mapping[str, object], tomllib.load(source))
    general = config.get("General", {})
    if not is_mapping(general) or not isinstance(key := general.get("AuthKey", ""), str):
        raise ValueError("Invalid BeamMP authentication settings.")
    key = key.strip()
    return (BeamMPAuthKey(key),) if key else ()


def create_server_config(directory: Path, *, name: str, port: int | None, auth_key: str) -> None:
    """Write a complete configuration. BeamMP reports missing keys as type errors."""
    general = {
        "Name": name,
        "Description": "",
        "Tags": "Freeroam",
        "IP": "::",
        "Port": DEFAULT_PORT if port is None else port,
        "Private": DEFAULT_PRIVATE,
        "AuthKey": auth_key,
        "Map": DEFAULT_MAP,
        "AllowGuests": DEFAULT_ALLOW_GUESTS,
        "MaxPlayers": DEFAULT_MAX_PLAYERS,
        "MaxCars": DEFAULT_MAX_CARS,
        "ResourceFolder": RESOURCE_FOLDER,
        "Debug": False,
        "InformationPacket": True,
        "LogChat": True,
    }
    misc = {"ImScaredOfUpdates": True, "UpdateReminderTime": "30s"}
    atomic_create_bytes(directory / SERVER_CONFIG, tomli_w.dumps({"General": general, "Misc": misc}).encode())
    (directory / CLIENT_RESOURCES).mkdir(parents=True)
    (directory / RESOURCE_FOLDER / "Server").mkdir(parents=True)
