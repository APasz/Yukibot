from __future__ import annotations

import json
import runpy
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import authority_service
import config
from _authority import AuthorityResource
from _security import Access_Control, Power_Level
from host_platform import posix_ownership


class SecurityTests(unittest.TestCase):
    def test_access_control_imports_without_posix_account_modules(self) -> None:
        with patch.dict(sys.modules, {"grp": None, "pwd": None}):
            namespace = runpy.run_path(str(Path(__file__).resolve().parents[1] / "_security.py"))
        self.assertIn("Access_Control", namespace)

    def test_posix_ownership_fails_explicitly_on_windows(self) -> None:
        with patch("host_platform.IS_POSIX", False), self.assertRaisesRegex(NotImplementedError, "POSIX file ownership"):
            posix_ownership()

    def test_power_level_order_includes_visitor_between_guest_and_user(self) -> None:
        self.assertLess(Power_Level.guest, Power_Level.visitor)
        self.assertLess(Power_Level.visitor, Power_Level.user)
        self.assertLess(Power_Level.user, Power_Level.admin)
        self.assertLess(Power_Level.admin, Power_Level.sudo)
        self.assertLess(Power_Level.sudo, Power_Level.root)

    def test_access_control_accepts_plural_role_aliases(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"VISITORS": [0], "USERS": [1], "ADMINS": [2], "SUDOERS": [3], "ROOTS": [4]}))
            acl = Access_Control(pointer)

        self.assertEqual(acl.level_of(0), Power_Level.visitor)
        self.assertEqual(acl.level_of(1), Power_Level.user)
        self.assertEqual(acl.level_of(2), Power_Level.admin)
        self.assertEqual(acl.level_of(3), Power_Level.sudo)
        self.assertEqual(acl.level_of(4), Power_Level.root)

    def test_access_control_preserves_legacy_numeric_levels(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"2": [20], "3": [30]}))
            acl = Access_Control(pointer)

        self.assertEqual(acl.level_of(20), Power_Level.sudo)
        self.assertEqual(acl.level_of(30), Power_Level.root)

    def test_boolean_ids_and_role_keys_cannot_grant_access(self) -> None:
        roles, problems = Access_Control._parse_roles({"root": [False, True, "42"], True: [5], "guest": [0, 1]})
        self.assertEqual(roles, {0: Power_Level.guest, 1: Power_Level.guest, 42: Power_Level.root})
        self.assertIn("Unknown level True: skipping group", problems)
        for value in (False, True):
            self.assertIn(f"Bad user id {value} under 'root': skipping", problems)
            self.assertIsNone(Access_Control.parse_level(value))

    def test_malformed_ids_do_not_discard_valid_roles(self) -> None:
        roles, problems = Access_Control._parse_roles({"admins": ["²", "1" * 5000, " 42 "]})
        self.assertEqual(roles, {42: Power_Level.admin})
        self.assertEqual(len(problems), 2)

    def test_boolean_lookup_cannot_use_a_numeric_role(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"root": [0, 1]}))
            acl = Access_Control(pointer)
            for value in (True, False):
                with self.assertRaisesRegex(ValueError, "integer"):
                    acl.level_of(value)

    def test_admin_can_only_promote_and_demote_up_to_user(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"admin": [100], "user": [200]}))
            acl = Access_Control(pointer)

            promoted = acl.promote(100, 300)
            self.assertEqual(promoted, Power_Level.visitor)
            self.assertEqual(acl.level_of(300), Power_Level.visitor)

            with self.assertRaises(PermissionError):
                acl.promote(100, 200)

            demoted = acl.demote(100, 300)
            self.assertEqual(demoted, Power_Level.guest)
            self.assertEqual(acl.level_of(300), Power_Level.guest)

            payload = json.loads(pointer.read_text())
            self.assertEqual(payload["visitor"], [])
            self.assertEqual(payload["user"], [200])
            self.assertEqual(payload["admin"], [100])
            self.assertEqual(payload["sudo"], [])
            self.assertEqual(payload["root"], [])

    def test_sudo_can_only_promote_and_demote_up_to_admin(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"sudo": [500], "admin": [400], "user": [300]}))
            acl = Access_Control(pointer)

            promoted = acl.promote(500, 300)
            self.assertEqual(promoted, Power_Level.admin)
            self.assertEqual(acl.level_of(300), Power_Level.admin)

            demoted = acl.demote(500, 400)
            self.assertEqual(demoted, Power_Level.user)
            self.assertEqual(acl.level_of(400), Power_Level.user)

            with self.assertRaises(PermissionError):
                acl.promote(500, 300)

            payload = json.loads(pointer.read_text())
            self.assertEqual(payload["visitor"], [])
            self.assertEqual(payload["user"], [400])
            self.assertEqual(sorted(payload["admin"]), [300])
            self.assertEqual(payload["sudo"], [500])
            self.assertEqual(payload["root"], [])

    def test_root_can_only_promote_and_demote_up_to_sudo(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"root": [900], "sudo": [800], "admin": [700]}))
            acl = Access_Control(pointer)

            promoted = acl.promote(900, 700)
            self.assertEqual(promoted, Power_Level.sudo)
            self.assertEqual(acl.level_of(700), Power_Level.sudo)

            demoted = acl.demote(900, 800)
            self.assertEqual(demoted, Power_Level.admin)
            self.assertEqual(acl.level_of(800), Power_Level.admin)

            with self.assertRaises(PermissionError):
                acl.promote(900, 700)

            payload = json.loads(pointer.read_text())
            self.assertEqual(payload["visitor"], [])
            self.assertEqual(sorted(payload["admin"]), [800])
            self.assertEqual(sorted(payload["sudo"]), [700])
            self.assertEqual(payload["root"], [900])

    def test_sudo_bulk_demote_to_guest_respects_manageable_levels(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"sudo": [500], "admin": [400], "user": [300], "visitor": [350], "root": [600]}))
            acl = Access_Control(pointer)

            removed = acl.demote_to_guest_many(500, [300, 350, 400, 500, 600, 700])

            self.assertEqual(removed, (300, 350, 400))
            self.assertEqual(acl.level_of(300), Power_Level.guest)
            self.assertEqual(acl.level_of(350), Power_Level.guest)
            self.assertEqual(acl.level_of(400), Power_Level.guest)
            self.assertEqual(acl.level_of(500), Power_Level.sudo)
            self.assertEqual(acl.level_of(600), Power_Level.root)

            payload = json.loads(pointer.read_text())
            self.assertEqual(payload["visitor"], [])
            self.assertEqual(payload["user"], [])
            self.assertEqual(payload["admin"], [])
            self.assertEqual(payload["sudo"], [500])
            self.assertEqual(payload["root"], [600])

    def test_admin_can_grant_visitor_to_guest(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"admin": [100]}))
            acl = Access_Control(pointer)

            granted = acl.grant_visitor(100, 200)

            self.assertEqual(granted, Power_Level.visitor)
            self.assertEqual(acl.level_of(200), Power_Level.visitor)

            payload = json.loads(pointer.read_text())
            self.assertEqual(payload["visitor"], [200])
            self.assertEqual(payload["user"], [])
            self.assertEqual(payload["admin"], [100])
            self.assertEqual(payload["sudo"], [])
            self.assertEqual(payload["root"], [])

    def test_grant_visitor_rejects_existing_privileged_user(self) -> None:
        with TemporaryDirectory() as tmp:
            pointer = Path(tmp) / "users.json"
            pointer.write_text(json.dumps({"admin": [100], "user": [200]}))
            acl = Access_Control(pointer)

            with self.assertRaisesRegex(ValueError, "already has User access"):
                acl.grant_visitor(100, 200)

    def test_remote_access_control_uses_authority_cache_path_by_default(self) -> None:
        with TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache" / "users.json"
            with (
                patch.object(config, "DATA_AUTHORITY_MODE", config.DataAuthorityMode.REMOTE),
                patch.object(authority_service, "authority_cache_path", return_value=cache_path),
                patch.object(authority_service, "load_authority_json", return_value={}) as load_authority_json,
            ):
                acl = Access_Control()

        self.assertEqual(acl.pointer, cache_path)
        load_authority_json.assert_called_once_with(AuthorityResource.USERS, cache_path)


if __name__ == "__main__":
    unittest.main()
