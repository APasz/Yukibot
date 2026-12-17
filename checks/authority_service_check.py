from __future__ import annotations

import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from multiprocessing.connection import Connection
from multiprocessing.sharedctypes import Synchronized
from multiprocessing.synchronize import Event as ProcessEvent
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

import pytest

import authority_service
import config
from user_preferences import DEFAULT_USER_SETTINGS, ModWebUserSettings
from _authority import read_pending


def test_name_mutation_queue_stops_after_failure_and_preserves_order() -> None:
    with (
        TemporaryDirectory() as directory,
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "DATA_AUTHORITY_CACHE_DIR", Path(directory)),
    ):
        first: dict[str, object] = {"kind": "set_names", "user_id": 1}
        later: dict[str, object] = {"kind": "set_names", "user_id": 2}
        for event in (first, first, later):
            authority_service.queue_remote_name_mutation(event)
        client = Mock()
        client.post_json.side_effect = (None, OSError("offline"), None)
        with patch.object(authority_service, "authority_client", return_value=client):
            assert authority_service.flush_remote_name_mutations() == 1
        assert client.post_json.call_count == 2
        assert read_pending(authority_service.authority_pending_names_path()) == [first, later]


def test_name_mutation_appended_during_flush_is_not_lost() -> None:
    with (
        TemporaryDirectory() as directory,
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "DATA_AUTHORITY_CACHE_DIR", Path(directory)),
    ):
        first: dict[str, object] = {"kind": "set_names", "user_id": 1}
        later: dict[str, object] = {"kind": "set_names", "user_id": 2}
        authority_service.queue_remote_name_mutation(first)
        sending, resume = Event(), Event()

        def send(*_args: object, **_kwargs: object) -> dict[str, object]:
            sending.set()
            if not resume.wait(timeout=5):
                raise TimeoutError("Test did not resume delivery")
            return {}

        client = Mock(post_json=Mock(side_effect=send))
        with patch.object(authority_service, "authority_client", return_value=client), ThreadPoolExecutor() as pool:
            try:
                flush = pool.submit(authority_service.flush_remote_name_mutations)
                assert sending.wait(timeout=5)
                append = pool.submit(authority_service.queue_remote_name_mutation, later)
                append.result(timeout=5)
            finally:
                resume.set()
            assert flush.result(timeout=5) == 1
        assert read_pending(authority_service.authority_pending_names_path()) == [later]


def test_corrupt_name_mutation_queue_is_preserved() -> None:
    with (
        TemporaryDirectory() as directory,
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "DATA_AUTHORITY_CACHE_DIR", Path(directory)),
    ):
        path = authority_service.authority_pending_names_path()
        contents = '{"kind": "set_names"}\n{invalid json\n'
        path.write_text(contents, encoding="utf-8")
        client = Mock()
        with patch.object(authority_service, "authority_client", return_value=client):
            with pytest.raises(ValueError, match="Invalid pending authority payload"):
                authority_service.flush_remote_name_mutations()
        client.post_json.assert_not_called()
        assert path.read_text(encoding="utf-8") == contents


def test_name_mutation_without_kind_is_rejected() -> None:
    with (
        TemporaryDirectory() as directory,
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "DATA_AUTHORITY_CACHE_DIR", Path(directory)),
    ):
        with pytest.raises(ValueError, match="non-empty kind"):
            authority_service.queue_remote_name_mutation({"user_id": 1})
        assert not authority_service.authority_pending_names_path().exists()


def _flush_in_process(
    directory: str,
    started: ProcessEvent,
    sending: ProcessEvent,
    duplicate: ProcessEvent,
    resume: ProcessEvent,
    call_count: Synchronized[int],
    result: Connection,
) -> None:
    config.DATA_AUTHORITY_MODE = config.DataAuthorityMode.REMOTE
    config.DATA_AUTHORITY_CACHE_DIR = Path(directory)

    def send(*_args: object, **_kwargs: object) -> dict[str, object]:
        with call_count.get_lock():
            call_count.value += 1
            if call_count.value > 1:
                duplicate.set()
        sending.set()
        if not resume.wait(timeout=10):
            raise TimeoutError("Test did not resume delivery")
        return {}

    client = Mock(post_json=Mock(side_effect=send))
    with patch.object(authority_service, "authority_client", return_value=client):
        started.set()
        result.send(authority_service.flush_remote_name_mutations())
    result.close()


def test_only_one_process_delivers_a_shared_queue() -> None:
    context = multiprocessing.get_context("spawn")
    with (
        TemporaryDirectory() as directory,
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "DATA_AUTHORITY_CACHE_DIR", Path(directory)),
    ):
        authority_service.queue_remote_name_mutation({"kind": "set_names", "user_id": 1})
        first_started = context.Event()
        second_started = context.Event()
        sending = context.Event()
        duplicate = context.Event()
        resume = context.Event()
        call_count = context.Value("i", 0)
        first_recv, first_send = context.Pipe(duplex=False)
        second_recv, second_send = context.Pipe(duplex=False)
        first = context.Process(
            target=_flush_in_process, args=(directory, first_started, sending, duplicate, resume, call_count, first_send)
        )
        second = context.Process(
            target=_flush_in_process, args=(directory, second_started, sending, duplicate, resume, call_count, second_send)
        )
        try:
            first.start()
            assert sending.wait(timeout=10)
            second.start()
            assert second_started.wait(timeout=10)
            assert not duplicate.wait(timeout=1)
            resume.set()
            first.join(timeout=10)
            second.join(timeout=10)
            assert first.exitcode == 0 and second.exitcode == 0
            assert sorted((first_recv.recv(), second_recv.recv())) == [0, 1]
            assert call_count.value == 1
        finally:
            resume.set()
            for process in (first, second):
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
            for connection in (first_recv, first_send, second_recv, second_send):
                connection.close()


@pytest.mark.parametrize("status, expected_error", [(409, "changed since"), (404, "Update the authority")])
def test_checked_settings_save_maps_conflicts_and_rejects_old_authorities(
    tmp_path: Path,
    status: int,
    expected_error: str,
) -> None:
    from requests import HTTPError, Response

    response = Response()
    response.status_code = status
    client = Mock()
    client.post_json.side_effect = HTTPError(response=response)
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "DATA_AUTHORITY_CACHE_DIR", tmp_path),
        patch.object(authority_service, "authority_client", return_value=client),
        pytest.raises((ValueError, RuntimeError), match=expected_error),
    ):
        authority_service.mutate_remote_user_settings(user_id=42, settings=DEFAULT_USER_SETTINGS, expected_revision="a" * 64)
    client.post_json.assert_called_once_with(
        "/authority/user-settings/mutate-checked",
        {"user_id": 42, "settings": DEFAULT_USER_SETTINGS.model_dump(mode="json"), "expected_revision": "a" * 64},
    )
    assert not (tmp_path / "user_settings.json").exists()


@pytest.mark.parametrize("cache_fails", [False, True])
def test_remote_settings_receipts_are_validated_before_cache_changes(tmp_path: Path, cache_fails: bool) -> None:
    settings = ModWebUserSettings(country=config.Country.AUSTRALIA)
    client = Mock()
    client.post_json.return_value = {"data": {"version": 1, "users": {}}}
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(config, "DATA_AUTHORITY_CACHE_DIR", tmp_path),
        patch.object(authority_service, "authority_client", return_value=client),
        patch.object(authority_service, "write_json_object", side_effect=OSError("Cache full") if cache_fails else None) as cache,
        patch.object(authority_service.log, "warning") as warning,
    ):
        with pytest.raises(RuntimeError, match="did not match"):
            authority_service.mutate_remote_user_settings(user_id=42, settings=settings)
        cache.assert_not_called()
        client.post_json.return_value = {"data": {"version": 1, "users": {"42": settings.model_dump(mode="json")}}}
        assert authority_service.mutate_remote_user_settings(user_id=42, settings=settings) == {42: settings}
        assert warning.call_count == int(cache_fails)


def test_invalid_settings_document_does_not_replace_the_cache(tmp_path: Path) -> None:
    client = Mock()
    client.post_json.return_value = {"data": {"version": 1, "users": {"42": {"country": "bad"}}}}
    with (
        patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
        patch.object(authority_service, "authority_client", return_value=client),
        patch.object(authority_service, "write_json_object") as cache,
        pytest.raises(ValueError),
    ):
        authority_service.mutate_remote_user_settings(user_id=42, settings=DEFAULT_USER_SETTINGS)
    cache.assert_not_called()
