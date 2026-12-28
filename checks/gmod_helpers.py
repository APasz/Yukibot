"""Garry’s Mod instances and a simulated Steam Workshop transport."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch

import aiohttp
from fastapi import FastAPI

from apps._config import App_Config, AppVersion
from apps.gmod import STEAM_UPDATE_PRESET, Gmod
from checks.mod_workspace_helpers import _node_workspace


def gmod_config(
    directory: Path,
    *,
    port: int | None = None,
    steam_update: bool = True,
    version: AppVersion | None = None,
) -> App_Config:
    return App_Config(
        name="gmod_alpha",
        instance_key="alpha",
        friendly_name="GMod Alpha",
        directory=directory,
        apps_dir=directory / "apps" / "gmod",
        join_port=port,
        scope="gmod",
        version=version,
        steam_update=STEAM_UPDATE_PRESET.build_config() if steam_update else None,
    )


def gmod_app(
    directory: Path,
    *,
    port: int | None = None,
    version: AppVersion | None = None,
) -> Gmod:
    with patch("apps._updater.resolve_steamcmd_command_prefix", return_value=("steamcmd",)):
        return Gmod(Mock(), Mock(), gmod_config(directory, port=port, version=version))


_COLLECTION_ENDPOINT = "https://api.steampowered.com/ISteamRemoteStorage/GetCollectionDetails/v1/"
_DETAILS_ENDPOINT = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"


@dataclass(frozen=True, slots=True)
class _SteamRequest:
    url: str
    data: dict[str, str]


class _FakeResponse:
    def __init__(self, payload: object, *, json_error: BaseException | None = None) -> None:
        self._payload = payload
        self._json_error = json_error

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(
        self,
        exception_type: object,
        exception: object,
        traceback: object,
    ) -> bool:
        del exception_type, exception, traceback
        return False

    def raise_for_status(self) -> None:
        return None

    async def json(self, *, content_type: str | None = None) -> object:
        del content_type
        if self._json_error is not None:
            raise self._json_error
        return self._payload


class _SteamTransport:
    def __init__(self, responder: Callable[[str, Mapping[str, str]], object]) -> None:
        self._responder = responder
        self.requests: list[_SteamRequest] = []
        self.failure: BaseException | None = None
        self.json_error: BaseException | None = None

    def post(self, url: str, *, data: Mapping[str, str]) -> _FakeResponse:
        self.requests.append(_SteamRequest(url=url, data=dict(data)))
        if self.failure is not None:
            raise self.failure
        return _FakeResponse(self._responder(url, data), json_error=self.json_error)


class _FakeSession:
    def __init__(self, transport: _SteamTransport) -> None:
        self._transport = transport

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(
        self,
        exception_type: object,
        exception: object,
        traceback: object,
    ) -> bool:
        del exception_type, exception, traceback
        return False

    def post(self, url: str, *, data: Mapping[str, str]) -> _FakeResponse:
        return self._transport.post(url, data=data)


class _FakeSessionFactory:
    def __init__(self, transport: _SteamTransport) -> None:
        self._transport = transport
        self.timeouts: list[aiohttp.ClientTimeout] = []

    def __call__(self, *, timeout: aiohttp.ClientTimeout) -> aiohttp.ClientSession:
        self.timeouts.append(timeout)
        return cast(aiohttp.ClientSession, cast(object, _FakeSession(self._transport)))


def _collection_payload(collection_id: str, child_ids: tuple[str, ...]) -> dict[str, object]:
    return {
        "response": {
            "collectiondetails": [
                {
                    "publishedfileid": collection_id,
                    "result": 1,
                    "children": [{"publishedfileid": item_id} for item_id in child_ids],
                }
            ]
        }
    }


def _detail(
    item_id: str,
    *,
    title: str,
    result: int = 1,
    description: str = "",
    revision: int | str | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "publishedfileid": item_id,
        "result": result,
        "title": title,
        "description": description,
        "time_created": 1_700_000_000,
    }
    if revision is not None:
        payload["revision_change_number"] = revision
    return payload


def _details_payload(*details: Mapping[str, object]) -> dict[str, object]:
    return {"response": {"publishedfiledetails": list(details)}}


OFFLINE_COLLECTION = "18446744073709551615"
_TITLES = {"100": "Sandbox essentials", "200": "Wire tools", "300": "Precision builder"}


def _respond(url: str, data: Mapping[str, str]) -> object:
    if url == _COLLECTION_ENDPOINT:
        collection = data["publishedfileids[0]"]
        if collection == OFFLINE_COLLECTION:
            raise TimeoutError()
        return _collection_payload(collection, ("200", "300"))
    assert url == _DETAILS_ENDPOINT
    return _details_payload(
        *(
            _detail(item, title=_TITLES.get(item, f"Addon {item}"))
            for key, item in data.items()
            if key.startswith("publishedfileids")
        )
    )


@contextmanager
def workshop_api(directory: Path) -> Generator[tuple[FastAPI, Gmod, Mock, _SteamTransport]]:
    game = gmod_app(directory)
    api, acl = _node_workspace(game)
    transport = _SteamTransport(_respond)
    with patch.object(game.workshop_source, "_session_factory", _FakeSessionFactory(transport)):
        yield api, game, acl, transport
