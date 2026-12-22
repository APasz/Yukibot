from __future__ import annotations

import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cache_safety import prepare_disk_cache_directory, prepare_private_cache_directory

if os.name == "nt":
    import _winapi

    import ntsecuritycon
    import win32security

    from checks.windows_acl_helpers import grant_everyone, granted_sids


class CacheSafetyTests(unittest.TestCase):
    def test_default_cache_location_is_left_to_the_caller(self) -> None:
        self.assertIsNone(prepare_private_cache_directory(None))
        self.assertIsNone(prepare_disk_cache_directory(None))

    def test_disk_cache_checks_the_expanded_directory(self) -> None:
        with TemporaryDirectory() as directory, patch.dict(os.environ, CACHE_ROOT=directory):
            path = Path("$CACHE_ROOT") / "sessions"
            expected = Path(directory) / "sessions"
            self.assertEqual(prepare_disk_cache_directory(path), str(expected))
            self.assertTrue(expected.is_dir())
            if os.name == "nt":
                grant_everyone(expected, ntsecuritycon.FILE_READ_DATA)
            else:
                expected.chmod(0o777)
            with self.assertRaises(ValueError):
                prepare_disk_cache_directory(path)

    def test_disk_cache_refuses_paths_that_would_expand_again(self) -> None:
        with TemporaryDirectory() as directory, patch.dict(os.environ, CACHE_ROOT=directory, REDIRECT="$CACHE_ROOT"):
            with self.assertRaisesRegex(ValueError, "stable path"):
                prepare_disk_cache_directory(Path("$REDIRECT") / "sessions")
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_private_cache_directory_is_created_with_owner_only_permissions(self) -> None:
        with TemporaryDirectory() as directory:
            cache_directory = Path(directory) / "sessions" / "drafts"

            prepared_directory = prepare_private_cache_directory(cache_directory)

            self.assertEqual(prepared_directory, str(cache_directory))
            self.assertEqual(prepare_private_cache_directory(cache_directory), prepared_directory)
            self.assertEqual(prepare_private_cache_directory(cache_directory.parent), str(cache_directory.parent))
            if os.name == "nt":
                self.assertEqual(granted_sids(cache_directory), granted_sids(Path(directory)))
            else:
                self.assertEqual(cache_directory.stat().st_mode & 0o777, 0o700)

    def test_cache_rejects_an_existing_file_without_changing_it(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sessions"
            path.write_bytes(b"original")
            with self.assertRaisesRegex(ValueError, "not a directory"):
                prepare_private_cache_directory(path)
            self.assertEqual(path.read_bytes(), b"original")

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks")
    def test_cache_rejects_symlinks_even_if_installed_during_creation(self) -> None:
        with TemporaryDirectory() as directory:
            link = Path(directory) / "sessions"
            target = Path(directory) / "target"
            target.mkdir(mode=0o700)
            with patch("cache_safety._create_cache_directory", side_effect=lambda path: path.symlink_to(target)):
                with self.assertRaisesRegex(ValueError, "symlink"):
                    prepare_private_cache_directory(link)
            target.rmdir()
            with self.assertRaisesRegex(ValueError, "symlink"):
                prepare_private_cache_directory(link)
            self.assertFalse(target.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits")
    def test_group_or_world_writable_cache_directory_is_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            cache_directory = Path(directory) / "cache"
            cache_directory.mkdir(mode=0o700)
            cache_directory.chmod(stat.S_IRWXU | stat.S_IWGRP)

            with self.assertRaisesRegex(ValueError, "group- or world-writable"):
                prepare_private_cache_directory(cache_directory)


@unittest.skipUnless(os.name == "nt", "Windows access control")
class WindowsCacheSafetyTests(unittest.TestCase):
    def test_rechecks_access_and_rejects_direct_and_inheritable_grants_without_repairing(self) -> None:
        for flags in (0, win32security.OBJECT_INHERIT_ACE | win32security.INHERIT_ONLY_ACE):
            with self.subTest(flags=flags), TemporaryDirectory() as directory:
                path = Path(directory) / "cache"
                prepare_private_cache_directory(path)
                grant_everyone(path, ntsecuritycon.FILE_WRITE_DATA, flags)
                with self.assertRaisesRegex(ValueError, "other accounts"):
                    prepare_private_cache_directory(path)
                self.assertIn("S-1-1-0", granted_sids(path))

    def test_untrusted_owner_missing_acl_and_incomplete_inheritance_are_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            for sddl, message in (
                ("O:WDD:P(A;OICI;FA;;;OW)", "owner"),
                ("O:SY", "no access control list"),
                ("O:SYD:P(A;;FA;;;SY)", "extend to files"),
                ("O:SYD:P(A;OICI;FA;;;SY)(A;;FR;;;WD)", "other accounts"),
                ("O:SYD:P(A;OICI;FA;;;SY)(A;OIIO;FW;;;WD)", "other accounts"),
            ):
                descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(sddl, 1)
                with self.subTest(sddl=sddl), patch("cache_safety._directory_security", return_value=descriptor):
                    with self.assertRaisesRegex(ValueError, message):
                        prepare_private_cache_directory(Path(directory))

    def test_cannot_read_permissions_fails_closed(self) -> None:
        error = win32security.error(5, "GetSecurityInfo", "Access denied")
        with TemporaryDirectory() as directory, patch.object(win32security, "GetSecurityInfo", side_effect=error):
            with self.assertRaisesRegex(ValueError, "Cannot verify"):
                prepare_private_cache_directory(Path(directory))

    def test_directory_junction_is_rejected(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "target"
            target.mkdir(mode=0o700)
            link = root / "cache"
            _winapi.CreateJunction(str(target), str(link))
            for path in (link, link / "sessions" / "drafts", root / "missing" / ".." / link.name / "sessions"):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "reparse point"):
                    prepare_private_cache_directory(path)
            with patch.dict(os.environ, CACHE_ROOT=str(root / "missing" / ".." / link.name)):
                with self.assertRaisesRegex(ValueError, "reparse point"):
                    prepare_disk_cache_directory(Path("%CACHE_ROOT%") / "sessions")
            self.assertEqual(list(target.iterdir()), [])
            self.assertFalse((root / "missing").exists())

    def test_normalised_cache_path_is_returned_to_diskcache(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "missing" / ".." / "sessions"
            self.assertEqual(prepare_disk_cache_directory(path), str(root / "sessions"))
            self.assertTrue((root / "sessions").is_dir())
            self.assertFalse((root / "missing").exists())


if __name__ == "__main__":
    unittest.main()
