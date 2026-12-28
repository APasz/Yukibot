"""Local mod archives and a simulated Factorio Mod Portal."""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncGenerator, Generator
from contextlib import contextmanager, nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

import aiohttp
from fastapi.testclient import TestClient
from httpx2 import Response
from modmux.models import ModID, Provider
from modmux.modmux_errors import NotFound, ProviderError

from apps._config import App_Config, AppVersion
from apps._mod import Mod_Manager, humanise_mod_identifier
from apps._mod_workspace import FactorioModPreview, ModCatalogue, ModResults
from apps.factorio import Mod_Factorio, factorio_server_settings_path
from checks.mod_workspace_helpers import _node_workspace
from checks.node_api_helpers import _build_app

MODS = "/api/node/apps/factorio_lab/mods"
PORTAL = f"{MODS}/factorio"
HOST = "https://mods.factorio.com"
LINK = {"url": f"{HOST}/mod/root/downloads?from=link#versions"}


def mod_zip(
    name: str,
    version: str,
    dependencies: tuple[str, ...],
    game: str = "2.0",
    *,
    homepage: str | None = None,
) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr(
            "info.json",
            json.dumps(
                dict(
                    name=name,
                    version=version,
                    homepage=homepage,
                    factorio_version=game,
                    dependencies=dependencies,
                )
            ),
        )
    return data.getvalue()


class Lab:
    def __init__(self, root: Path) -> None:
        self.root = root
        folder = root / "mods"
        folder.mkdir()
        (root / "data").mkdir()
        self.settings = factorio_server_settings_path(root)
        self.settings.write_text(json.dumps({"username": "test", "token": "private-token"}))
        cfg = App_Config(
            name="factorio_lab",
            scope="factorio",
            instance_key="lab",
            friendly_name="Lab",
            directory=root,
            apps_dir=root,
            mods_dir=folder,
            version=AppVersion(main="2.0.68"),
        )
        self.manager = Mod_Manager(cfg, mod_cls=Mod_Factorio, db_path=root / "mods.jsonl")
        self.app = _build_app(self.manager, cfg=cfg)
        self.manager.bind_app(self.app)
        self.actor = 42
        self.api, self.acl = _node_workspace(self.app, actor=lambda: self.actor)
        self.client = TestClient(self.api)
        self.releases: dict[str, list[dict[str, object]]] = {}
        self.archives: dict[str, bytes] = {}
        self.lookups: list[str] = []
        self.downloads: list[str] = []
        self.declare_size = False
        self.bodies_read: list[str] = []

    def start_game(self) -> None:
        assert isinstance(self.app.check_running, Mock)
        self.app.check_running.return_value = True

    def add(
        self,
        name: str,
        version: str = "1.0.0",
        *dependencies: str,
        game: str = "2.0",
        installed: bool = False,
        homepage: str | None = None,
    ) -> Path:
        file_name = f"{name}_{version}.zip"
        info = dict(factorio_version=game, dependencies=dependencies)
        if installed and homepage is None:
            homepage = f"{HOST}/mod/{name}"
        content = mod_zip(name, version, dependencies, game, homepage=homepage)
        path = self.manager.folder / file_name
        if installed:
            path.write_bytes(content)
        url = f"/download/{name}/{version}"
        self.archives[HOST + url] = content
        self.releases.setdefault(name, []).append(
            dict(
                version=version,
                download_url=url,
                file_name=file_name,
                sha1=hashlib.sha1(content).hexdigest(),
                info_json=info,
                released_at="2026-01-01T00:00:00Z",
            )
        )
        return path

    async def metadata(self, provider: Provider, mod_id: ModID, *, author_resolution: bool) -> SimpleNamespace:
        assert provider is Provider.WUBE and not author_resolution
        name = mod_id.id
        self.lookups.append(name)
        if name == "outage":
            raise ProviderError("unavailable")
        if name == "malformed":
            raise ValueError("Invalid upstream data")
        if name not in self.releases:
            raise NotFound(name)
        title = humanise_mod_identifier(name, split_single_camel=True)
        return SimpleNamespace(slug=name, raw=dict(name=name, title=title, releases=self.releases[name]))

    def get(self, url: str, *, params: dict[str, str], allow_redirects: bool) -> nullcontext[SimpleNamespace]:
        assert allow_redirects and params == {"username": "test", "token": "private-token"}
        self.downloads.append(url)

        async def chunks(_size: int) -> AsyncGenerator[bytes]:
            self.bodies_read.append(url)
            yield self.archives[url]

        length = len(self.archives[url]) if self.declare_size else None
        return nullcontext(
            SimpleNamespace(status=200, headers={}, content_length=length, content=SimpleNamespace(iter_chunked=chunks))
        )

    @contextmanager
    def simulate_portal(self) -> Generator[None]:
        with (
            patch("apps.factorio.portal_http._REQUEST_INTERVAL", 0),
            patch("apps.factorio.mod_portal.Muxer.get_mod", side_effect=self.metadata),
            patch(
                "apps.factorio.mod_portal.aiohttp",
                SimpleNamespace(
                    ClientError=aiohttp.ClientError,
                    ClientTimeout=aiohttp.ClientTimeout,
                    ClientSession=Mock(return_value=nullcontext(SimpleNamespace(get=self.get))),
                ),
            ),
        ):
            yield

    def catalogue(self) -> ModCatalogue:
        response = self.client.get(f"{MODS}/catalogue")
        assert response.status_code == 200, response.text
        return ModCatalogue.model_validate(response.json()["catalogue"])

    def stage(self, *names: str) -> dict[str, str]:
        files = []
        for name in names:
            release = self.releases[name][-1]
            files.append(("upload", (str(release["file_name"]), self.archives[HOST + str(release["download_url"])])))
        reply = self.client.post(f"{MODS}/upload/inspect", files=files)
        assert reply.status_code == 200, reply.text
        return {"upload_id": reply.json()["upload_id"]}

    def preview(self, **options: object) -> FactorioModPreview:
        data = {"revision": self.catalogue().revision, "target": LINK, **options}
        response = self.client.post(f"{PORTAL}/preview", json=data)
        assert response.status_code == 200, response.text
        assert "private-token" not in response.text and "download_url" not in response.text
        return FactorioModPreview.model_validate_json(response.content)

    def apply(self, preview: FactorioModPreview, **options: object) -> Response:
        data = {"revision": self.catalogue().revision, "preview_id": preview.preview_id, **options}
        return self.client.post(f"{PORTAL}/apply", json=data)

    def check_updates(self) -> ModResults:
        catalogue = self.catalogue()
        ids = [row.id for row in catalogue.mods]
        response = self.client.post(
            f"{MODS}/batch",
            json=dict(
                revision=catalogue.revision,
                ids=ids,
                action="check_update",
            ),
        )
        assert response.status_code == 200, response.text
        batch = ModResults.model_validate_json(response.content)
        assert [result.id for result in batch.results] == ids
        return batch
