from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from _authority import AuthorityClient, pending_file_lock, read_json_object, write_json_object


class AuthorityClientTests(unittest.TestCase):
    def test_get_json_preserves_authentication_and_allows_a_shorter_request_timeout(self) -> None:
        with patch("_authority._http_sessions.session") as session:
            session.return_value.get.return_value.__enter__.return_value.json.return_value = {"ready": True}
            client = AuthorityClient("https://authority.invalid", "test-secret", 10.0)
            self.assertEqual(client.get_json("/authority/health", timeout=0.5), {"ready": True})
        session.return_value.get.assert_called_once_with(
            "https://authority.invalid/authority/health", headers={"Authorization": "Bearer test-secret"}, timeout=0.5,
        )


class AuthorityJsonWriteTests(unittest.TestCase):
    def test_pending_queue_requires_posix_before_creating_a_lock(self) -> None:
        with TemporaryDirectory() as directory, patch("_authority.IS_POSIX", False):
            root = Path(directory)
            with self.assertRaisesRegex(NotImplementedError, "POSIX"), pending_file_lock(root / "names", operation="queue"):
                self.fail("An unsupported host acquired the queue lock.")
            self.assertEqual(list(root.iterdir()), [])

    def test_write_json_object_persists_payload(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "authority" / "bot_registry.json"

            write_json_object(path, {"beta": 2, "alpha": 1})

            self.assertEqual(read_json_object(path), {"alpha": 1, "beta": 2})

    def test_write_json_object_cleans_up_when_sync_fails(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bot_registry.json"
            with patch("_authority.os.fsync", side_effect=OSError("sync failed")):
                with self.assertRaisesRegex(OSError, "sync failed"):
                    write_json_object(path, {"updated": True})
            self.assertFalse(path.exists())
            self.assertEqual(list(path.parent.glob(f".{path.name}.*.tmp")), [])

    def test_write_json_object_preserves_existing_file_when_replace_fails(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bot_registry.json"
            path.write_text(json.dumps({"existing": True}), encoding="utf-8")
            path_type = type(path)

            with patch.object(path_type, "replace", autospec=True, side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    write_json_object(path, {"updated": True})

            self.assertEqual(read_json_object(path), {"existing": True})
            self.assertEqual(list(path.parent.glob(f".{path.name}.*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
