"""Workshop identifiers and configuration shared by the game, node and Portal."""

import re
from collections.abc import Sequence
from typing import Annotated, Self
from urllib.parse import parse_qs, urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

_MAX_ID = (1 << 64) - 1
_ID = re.compile(r"[1-9][0-9]{0,19}")
STEAM_WORKSHOP_HOST = "steamcommunity.com"
STEAM_WORKSHOP_PATH = "/sharedfiles/filedetails"
_STEAM_HOSTS = frozenset((STEAM_WORKSHOP_HOST, f"www.{STEAM_WORKSHOP_HOST}"))


def workshop_id(value: object) -> str:
    """Keep Steam's unsigned 64-bit IDs as decimal strings throughout the API."""
    if not isinstance(value, str):
        raise TypeError("Steam Workshop ID must be text.")
    value = value.strip()
    if not _ID.fullmatch(value) or int(value) > _MAX_ID:
        raise ValueError("Enter a non-zero decimal Steam Workshop ID.")
    return value


def workshop_reference(value: object) -> str:
    """Extract a single ID from user input without following arbitrary links."""
    if not isinstance(value, str):
        raise TypeError("Steam Workshop references must be text.")
    value = value.strip()
    if _ID.fullmatch(value):
        return workshop_id(value)
    error = "Enter a Steam Workshop ID or official Steam Workshop URL."
    # urlsplit strips tabs and line breaks, potentially joining two IDs into a third.
    if any(char in value for char in "\t\r\n"):
        raise ValueError(error)
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(error) from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname not in _STEAM_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
        or parsed.path.rstrip("/") != STEAM_WORKSHOP_PATH
    ):
        raise ValueError(error)
    ids = parse_qs(parsed.query, keep_blank_values=True).get("id", ())
    if len(ids) != 1:
        raise ValueError("The URL must include exactly one Workshop item ID.")
    return workshop_id(ids[0])


def workshop_url(item_id: str) -> str:
    return f"https://{STEAM_WORKSHOP_HOST}{STEAM_WORKSHOP_PATH}/?id={item_id}"


def workshop_ids(values: Sequence[object], *, deduplicate: bool = False) -> tuple[str, ...]:
    if isinstance(values, str | bytes):
        raise TypeError("Workshop IDs must be a list of strings.")
    ids = dict.fromkeys(workshop_id(item) for item in values)
    if not deduplicate and len(ids) != len(values):
        raise ValueError("Workshop IDs must not contain duplicates.")
    return tuple(ids)


def validate_client_ids(collection_id: str | None, item_ids: tuple[str, ...]) -> None:
    if collection_id is not None and collection_id in item_ids:
        raise ValueError("Client content must not include the configured Workshop collection ID.")


WorkshopId = Annotated[str, AfterValidator(workshop_id)]
WorkshopIds = Annotated[tuple[str, ...], AfterValidator(workshop_ids)]
WorkshopReference = Annotated[str, Field(max_length=2048), AfterValidator(workshop_reference)]


class WorkshopState(BaseModel):
    """Persisted client delivery and the resolved membership of this collection only."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    collection_id: WorkshopId | None
    collection_title: str | None = Field(min_length=1)
    auto_update: StrictBool
    server_mounted_count: StrictInt = Field(ge=0)
    client_content_ids: WorkshopIds

    @model_validator(mode="after")
    def consistent_collection(self) -> Self:
        if self.collection_id is None and (self.collection_title or self.server_mounted_count):
            raise ValueError("Mounted items and title require a Workshop collection.")
        validate_client_ids(self.collection_id, self.client_content_ids)
        return self
