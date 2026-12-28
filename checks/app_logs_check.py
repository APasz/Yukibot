"""Checks for registered instance logs, capture rotation and streamed downloads."""

from __future__ import annotations

import asyncio
import gzip
import io
import os
from dataclasses import replace
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZIP_STORED, ZipFile

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect
from starlette.types import Message

from _security import Power_Level
from apps._config import App_Config
from apps._logs import (
    InstanceLogs,
    InstanceLog,
    LogListing,
    LogPattern,
    LogSource,
    instance_logs,
    maintain_captures,
    rotate_captures,
)
from apps.minecraft import Minecraft
from apps.sevendays import SevenDays
from node_api.logs import archive_chunks, download_archive, download_log, preview_log
from node_api.request_auth import NodeRequestContext
from node_api.service import NodeApiService
from node_auth import NodeApiScope


class _Instance:
    active_game_log: Path | None = None
    game_log_patterns: ClassVar[tuple[LogPattern, ...]] = Minecraft.game_log_patterns

    def __init__(self, directory: Path):
        self.directory = directory
        self.dir_log = directory / "managed"
        self.dir_log.mkdir()
        self.server_log: Path | None = directory / "logs/latest.log"

    def check_running(self) -> bool:
        return True


def test_catalog_restricts_sources_and_ignores_links(tmp_path: Path) -> None:
    app = _Instance(tmp_path)
    (tmp_path / "logs").mkdir()
    current = tmp_path / "logs/latest.log"
    current.write_text("current")
    (tmp_path / "logs/debug.log").hardlink_to(current)
    (tmp_path / "logs/private.json").write_text("private")
    (tmp_path / "logs/old.log.gz").symlink_to(tmp_path / "logs/private.json")
    (tmp_path / "crash-reports").symlink_to(app.dir_log)
    (app.dir_log / "crash-not-a-report.txt").write_text("secret")
    (app.dir_log / "stdout.log").write_text("output")
    files = instance_logs(app, restricted=frozenset())
    assert {item.info.name for item in files} == {"latest.log", "stdout.log"}
    visible = instance_logs(app, restricted=frozenset([LogSource.GAME]))
    assert [item.info.name for item in visible] == ["stdout.log"]
    game = next(item for item in files if item.info.source is LogSource.GAME)
    (tmp_path / "logs").rename(tmp_path / "old")
    (tmp_path / "logs").symlink_to(tmp_path / "old")
    with pytest.raises(HTTPException, match="changed"):
        preview_log(game, 100)


def test_managed_rotation_is_compressed_scoped_and_bounded(tmp_path: Path) -> None:
    app = _Instance(tmp_path)
    output = app.dir_log / "stdout.log"
    errors = app.dir_log / "errout.log"
    output.write_text("hello\n" * 1000)
    errors.touch()
    update = app.dir_log / "steamcmd-update.log"
    update.write_text("keep")
    rotate_captures(app.dir_log)
    assert not output.exists() and errors.exists()
    history = app.dir_log / "captures"
    old = history / "20000101T000000000000Z-errout.log.gz"
    old.touch()
    unrelated = history / "other.log.gz"
    unrelated.touch()
    maintain_captures(app.dir_log, InstanceLogs())
    assert not old.exists() and unrelated.exists()
    saved = next(history.glob("*-stdout.log.gz"))
    assert gzip.decompress(saved.read_bytes()) == b"hello\n" * 1000
    listing = instance_logs(app, restricted=frozenset())
    archived = next(item for item in listing if item.info.historical)
    assert not archived.info.active
    assert preview_log(archived, 100).lines == ("hello",) * 100
    output.write_text("next")
    rotate_captures(app.dir_log)
    maintain_captures(app.dir_log, InstanceLogs(retention_bytes=1))
    assert list(history.iterdir()) == [unrelated]
    assert update.read_text() == "keep"


def test_log_preview_reads_only_the_tail_of_the_listed_snapshot(tmp_path: Path) -> None:
    app = _Instance(tmp_path)
    output = app.dir_log / "stdout.log"
    output.write_bytes(b"earlier\n" * 50_000 + b"one\r\ntwo")
    item, = instance_logs(app, restricted=frozenset())
    with output.open("ab") as stream:
        stream.write(b" more\nnewer\n")
    handle = io.BytesIO(output.read_bytes())
    with patch.object(InstanceLog, "open", return_value=handle), patch.object(handle, "read", wraps=handle.read) as read:
        preview = preview_log(item, 2)
    assert preview.lines == ("one", "two") and preview.truncated
    assert sum(call.args[0] for call in read.call_args_list) < item.info.size // 2
    with (
        patch.object(InstanceLog, "open", return_value=io.BytesIO(b"restarted")),
        pytest.raises(HTTPException) as changed,
    ):
        preview_log(item, 2)
    assert changed.value.status_code == 409


def test_interrupted_compression_retries_a_partial_stage_in_one_pass(tmp_path: Path) -> None:
    app = _Instance(tmp_path)
    (app.dir_log / "stdout.log").write_bytes(b"intact")
    rotate_captures(app.dir_log)
    source, = (app.dir_log / "captures").iterdir()
    stage = source.with_name(f".{source.name}.tmp")
    stage.write_bytes(b"incomplete")
    maintain_captures(app.dir_log, InstanceLogs())
    assert not source.exists() and not stage.exists()
    assert gzip.decompress(source.with_suffix(".log.gz").read_bytes()) == b"intact"


def test_interrupted_compression_counts_a_capture_once(tmp_path: Path) -> None:
    app = _Instance(tmp_path)
    original = b"previous session\n" * 100
    (app.dir_log / "stdout.log").write_bytes(original)
    rotate_captures(app.dir_log)
    maintain_captures(app.dir_log, InstanceLogs())
    archive = next((app.dir_log / "captures").glob("*.gz"))
    # Simulate a stop after publishing the archive but before unlinking the original.
    source = archive.with_suffix("")
    source.write_bytes(original)
    maintain_captures(app.dir_log, InstanceLogs(retention_bytes=archive.stat().st_size + 1))
    assert not source.exists()
    assert gzip.decompress(archive.read_bytes()) == original


def test_launch_preserves_previous_session_before_writers_truncate(
    tmp_path: Path,
) -> None:
    app = object.__new__(SevenDays)
    app.cfg = App_Config(
        name="test",
        instance_key="test",
        scope="sevendays",
        directory=tmp_path,
        apps_dir=tmp_path,
    )
    app.dir_log = tmp_path
    stdout = tmp_path / "stdout.log"
    stderr = tmp_path / "errout.log"
    stdout.write_bytes(b"before restart")
    stderr.write_bytes(b"failed")

    async def launch() -> None:
        assert not stdout.exists() and not stderr.exists()
        stdout.write_bytes(b"running")

    async def run() -> None:
        with (
            patch.object(app, "require_supported_platform"),
            patch.object(app, "_prelaunch_tasks", AsyncMock()),
            patch.object(app, "_postlaunch_tasks", AsyncMock()),
            patch.object(app, "_launch_process", launch),
        ):
            await app._std_launch()
            app.schedule_log_maintenance()
            assert app._log_maintenance
            await app._log_maintenance

    asyncio.run(run())
    assert stdout.read_bytes() == b"running"
    assert {
        gzip.decompress(path.read_bytes()) for path in (tmp_path / "captures").iterdir()
    } == {b"before restart", b"failed"}


def test_zip_snapshots_active_files_and_reports_lost_entries(tmp_path: Path) -> None:
    app = _Instance(tmp_path)
    (tmp_path / "logs").mkdir()
    current = tmp_path / "logs/latest.log"
    content = os.urandom(1024**2)
    current.write_bytes(content)
    archive = tmp_path / "logs/old.log.gz"
    archive.write_bytes(gzip.compress(b"last session"))
    stdout = app.dir_log / "stdout.log"
    stdout.write_text("removed")
    listing = instance_logs(app, restricted=frozenset())
    stdout.unlink()
    with current.open("ab") as sink:
        sink.write(b"new")
    chunks = list(archive_chunks(listing))
    assert max(map(len, chunks)) < len(content)
    with ZipFile(io.BytesIO(b"".join(chunks))) as result:
        assert result.read("Game/latest.log") == content
        assert result.getinfo("Game/old.log.gz").compress_type == ZIP_STORED
        assert result.read("Game/old.log.gz") == archive.read_bytes()
        assert b"stdout.log" in result.read("incomplete.txt")


@pytest.mark.parametrize(("timestamp", "year"), [(0, 1980), (5_000_000_000, 2107)])
def test_zip_preserves_logs_outside_the_zip_date_range(
    tmp_path: Path, timestamp: int, year: int
) -> None:
    app = _Instance(tmp_path)
    (app.dir_log / "stdout.log").write_bytes(b"original")
    (item,) = instance_logs(app, restricted=frozenset())
    item = replace(item, info=item.info.model_copy(update={"modified": timestamp}))
    with ZipFile(io.BytesIO(b"".join(archive_chunks([item])))) as archive:
        member = archive.getinfo("Yukibot/stdout.log")
        assert member.date_time[0] == year
        assert archive.read(member) == b"original"


@pytest.mark.parametrize("archive", [False, True])
def test_interrupted_download_closes_the_open_file(
    tmp_path: Path, archive: bool
) -> None:
    app = _Instance(tmp_path)
    content = b"log bytes"
    (app.dir_log / "stdout.log").write_bytes(content)
    (item,) = instance_logs(app, restricted=frozenset())
    handle = io.BytesIO(content)

    async def interrupt(message: Message) -> None:
        if message["type"] == "http.response.body":
            raise OSError("Disconnected")

    async def run() -> None:
        response = (
            download_archive("example", [item]) if archive else download_log(item)
        )
        with pytest.raises(ClientDisconnect):
            await response(
                {"type": "http", "asgi": {"spec_version": "2.4"}},
                AsyncMock(),
                interrupt,
            )
        assert handle.closed

    with patch.object(InstanceLog, "open", return_value=handle):
        asyncio.run(run())


def test_node_logs_require_actor_and_apply_source_access(tmp_path: Path) -> None:
    instance = _Instance(tmp_path)
    instance.server_log = None
    app = Mock()
    app.check_running.return_value = True
    app.name = "example"
    app.directory = tmp_path
    app.dir_log = instance.dir_log
    app.server_log = None
    app.active_game_log = None
    app.game_log_patterns = SevenDays.game_log_patterns
    app.cfg.logs = InstanceLogs.model_validate({"root_only": ["Mods"]})
    (instance.dir_log / "stdout.log").write_text("hello")
    (tmp_path / "server_stdout.log").write_text("line\n" * 120)
    (tmp_path / "BepInEx").mkdir()
    (tmp_path / "BepInEx/LogOutput.log").write_text("private")
    service = NodeApiService()
    server = FastAPI()
    acl = Mock()
    acl.can.return_value = False
    acl.perm_check = AsyncMock()
    service.set_acl(acl)
    base = "/api/node/apps/example/logs"
    with (
        patch.object(service, "_resolve_app", return_value=app),
        patch.object(
            service.request_auth,
            "require_access",
            return_value=NodeRequestContext(None, 42),
        ) as access,
    ):
        service.register_routes(server)
        with TestClient(server) as client:
            listing = LogListing.model_validate(client.get(base).json())
            access.assert_called_once()
            assert access.call_args.kwargs["scopes"] == (NodeApiScope.LOGS_READ,)
            acl.perm_check.assert_awaited_once_with(42, Power_Level.sudo)
            assert len(listing.files) == 2
            item = next(
                item for item in listing.files if item.name == "server_stdout.log"
            )
            path = f"{base}/{item.id}"
            assert len(client.get(path + "/preview").json()["lines"]) == 100
            assert (
                len(client.get(path + "/preview?expanded=true").json()["lines"]) == 120
            )
            response = client.get(path + "/download")
            assert response.content == b"line\n" * 120
            assert response.headers["cache-control"] == "private, no-store"
            assert "attachment" in response.headers["content-disposition"]
            with ZipFile(
                io.BytesIO(
                    client.post(base + "/archive", json={"ids": [item.id]}).content
                )
            ) as selected:
                assert selected.namelist() == ["Game/server_stdout.log"]
            acl.can.return_value = True
            with ZipFile(
                io.BytesIO(client.post(base + "/archive", json={"ids": None}).content)
            ) as all_files:
                assert len(all_files.namelist()) == 3
            assert client.post(base + "/archive", json={"ids": []}).status_code == 422
            assert client.get(base + "/unknown/download").status_code == 422
            (tmp_path / "server_stdout.log").unlink()
            assert client.get(path + "/download").status_code == 409
            acl.perm_check.side_effect = PermissionError("Forbidden")
            assert client.get(base).status_code == 403
            assert client.post(base + "/archive", json={"ids": None}).status_code == 403
