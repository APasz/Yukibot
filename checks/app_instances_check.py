from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import MappingProxyType
from unittest.mock import Mock

import pytest

from apps._config_files import prepare_instance_config_update
from apps._instances import AppInstanceStore, set_instance_enabled


@pytest.fixture
def store(tmp_path: Path) -> AppInstanceStore:
    store = AppInstanceStore(tmp_path / "instances.json")
    store.write(
        {
            "alpha": {"enabled": True, "custom": {"keep": "value"}},
            "beta": {"enabled": False},
        }
    )
    return store


def test_updates_preserve_unknown_fields_and_other_instances(
    store: AppInstanceStore,
) -> None:
    assert store.update("alpha", {"friendly_name": "New name"}, remove=("enabled",))
    assert store.read() == {
        "alpha": {"friendly_name": "New name", "custom": {"keep": "value"}},
        "beta": {"enabled": False},
    }
    assert not store.update("alpha", {"friendly_name": "New name"})


def test_concurrent_client_pack_updates_preserve_every_instance(store: AppInstanceStore) -> None:
    keys = tuple(f"server_{index}" for index in range(8))
    store.write({key: {} for key in keys})
    ready = Barrier(len(keys), timeout=5)

    def mark_dirty(key: str) -> bool:
        ready.wait()
        return AppInstanceStore(store.path).update(key, {"client_pack_content_dirty": True})

    with ThreadPoolExecutor(max_workers=len(keys)) as workers:
        assert all(workers.map(mark_dirty, keys))
    assert store.read() == {key: {"client_pack_content_dirty": True} for key in keys}


def test_duplicate_add_and_missing_update_leave_file_unchanged(
    store: AppInstanceStore,
) -> None:
    original = store.path.read_bytes()
    with pytest.raises(ValueError, match="already exists"):
        store.add("alpha", {"enabled": False})
    with pytest.raises(ValueError, match="missing instance"):
        store.update("absent", {"enabled": True})
    assert store.path.read_bytes() == original


def test_write_failure_preserves_file_and_startup_snapshot(
    store: AppInstanceStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = store.path.read_bytes()
    snapshot = store.read()
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("disk failure")))
    with pytest.raises(OSError, match="disk failure"):
        set_instance_enabled(
            instances_path=store.path, instance_key="alpha", enabled=False, raw=snapshot
        )
    assert snapshot["alpha"] == {"enabled": True, "custom": {"keep": "value"}}
    assert store.path.read_bytes() == original
    assert list(store.path.parent.iterdir()) == [store.path]


def test_invalid_enabled_state_is_rejected_before_writing(
    store: AppInstanceStore,
) -> None:
    original = store.path.read_bytes()
    with pytest.raises(TypeError, match="boolean"):
        set_instance_enabled(
            instances_path=store.path, instance_key="alpha", enabled=1,  # pyright: ignore[reportArgumentType]
        )
    assert store.path.read_bytes() == original


def test_startup_disable_preserves_metadata_written_after_snapshot(
    store: AppInstanceStore,
) -> None:
    snapshot = store.read()
    store.update("alpha", {"version": {"main": "2.0"}})
    set_instance_enabled(
        instances_path=store.path, instance_key="beta", enabled=False, raw=snapshot
    )
    assert store.instance("alpha")["version"] == {"main": "2.0"}


def test_add_rejects_instance_keys_that_differ_only_in_case(
    store: AppInstanceStore,
) -> None:
    original = store.path.read_bytes()
    with pytest.raises(ValueError, match="already exists"):
        store.add("ALPHA", {"enabled": False})
    assert store.path.read_bytes() == original


def test_prepared_updates_share_persistence_encoding(store: AppInstanceStore) -> None:
    prepared = prepare_instance_config_update(store.path, "alpha", {"enabled": False})
    store.update("alpha", {"enabled": False})
    assert store.path.read_bytes() == prepared


@pytest.mark.parametrize(
    "source", ("[]", "null", "{broken", '{"alpha": null}', '{"alpha": []}')
)
def test_invalid_instance_documents_are_not_overwritten(
    store: AppInstanceStore, source: str
) -> None:
    store.path.write_text(source)
    with pytest.raises(ValueError):
        store.update("alpha", {"enabled": False})
    assert store.path.read_text() == source


def test_rollback_preserves_instances_added_after_removal(
    store: AppInstanceStore,
) -> None:
    removed = store.remove("alpha")
    store.add("gamma", {"enabled": True})
    store.add("alpha", removed)
    assert set(store.read()) == {"alpha", "beta", "gamma"}
    assert store.instance("alpha") == removed


def test_non_finite_numbers_are_rejected_before_replacing_file(
    store: AppInstanceStore,
) -> None:
    original = store.path.read_bytes()
    with pytest.raises(ValueError):
        store.update("alpha", {"points": float("nan")})
    assert store.path.read_bytes() == original


def test_write_accepts_read_only_mappings(store: AppInstanceStore) -> None:
    store.write(MappingProxyType({"alpha": {"enabled": False}}))
    assert store.read() == {"alpha": {"enabled": False}}


def test_enabled_noop_does_not_rewrite_file(
    store: AppInstanceStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = Mock(side_effect=AssertionError("unnecessary metadata write"))
    monkeypatch.setattr("apps._instances.write_json_object", write)
    set_instance_enabled(instances_path=store.path, instance_key="alpha", enabled=True)
    write.assert_not_called()
