from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import unittest
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch

import rupdater
from deployment_metadata import DeploymentMetadata
from restart_state import RestartKind


def _target_settings(*names: str) -> dict[str, dict[str, object]]:
    return {
        name: {
            "host": f"{name}.example.com",
            "user": "bot",
            "password": None,
            "remote_root": f"/srv/{name}",
            "restart_command": f"systemctl --user restart {name}",
        }
        for name in names
    }


class UpdateRemotesTests(unittest.TestCase):
    def test_parse_tracked_python_files_returns_paths(self) -> None:
        files = rupdater.parse_tracked_python_files("100644 abc 0\tmain.py\0" "100644 def 0\tapps/_app.py\0")

        self.assertEqual(files, [Path("main.py"), Path("apps/_app.py")])

    def test_parse_tracked_python_files_rejects_empty_output(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "no tracked Python files"):
            rupdater.parse_tracked_python_files("")

    def test_parse_tracked_project_files_returns_paths(self) -> None:
        files = rupdater.parse_tracked_project_files("100644 abc 0\tmain.py\0" "100644 def 0\tresources/logo.svg\0")

        self.assertEqual(files, [Path("main.py"), Path("resources/logo.svg")])

    def test_planned_sync_files_appends_required_project_files(self) -> None:
        files = rupdater.planned_sync_files([Path("main.py")])

        self.assertEqual(files, [
            Path("main.py"), Path("rupdater.py"), Path("deployment_metadata.py"),
            Path("config.py"), Path("pyproject.toml"), Path("uv.lock"),
        ])

    def test_planned_sync_files_deduplicates_required_project_files(self) -> None:
        files = rupdater.planned_sync_files([Path("main.py"), Path("rupdater.py"), Path("config.py"), Path("pyproject.toml")])

        self.assertEqual(files, [
            Path("main.py"), Path("rupdater.py"), Path("config.py"), Path("pyproject.toml"),
            Path("deployment_metadata.py"), Path("uv.lock"),
        ])

    def test_partial_updates_include_the_restart_helpers(self) -> None:
        files = rupdater.planned_sync_files([Path("main.py")])

        self.assertTrue({Path("rupdater.py"), Path("deployment_metadata.py"), Path("config.py")}.issubset(files))

    def test_configured_targets_deduplicates_names_in_configuration_order(self) -> None:
        targets = rupdater.remote_targets_from_json(raw={"targets": _target_settings("wakusei", "kousei", "portal")})
        with patch.object(rupdater, "load_remote_targets", return_value=targets):
            selected = rupdater.configured_targets(
                target_names=["portal", "wakusei", "portal"], target_file=Path("targets.json"),
            )

        self.assertEqual([target.name for target in selected], ["wakusei", "portal"])

    def test_configured_targets_defaults_to_every_configured_deployment(self) -> None:
        targets = rupdater.remote_targets_from_json(raw={"targets": _target_settings("sister-two", "primary", "web")})
        with patch.object(rupdater, "load_remote_targets", return_value=targets):
            selected = rupdater.configured_targets(target_names=[], target_file=Path("targets.json"))

        self.assertEqual(selected, list(targets.values()))

    def test_selected_targets_must_have_distinct_installations(self) -> None:
        settings = _target_settings("first", "second")
        settings["second"] = dict(settings["first"])
        targets = rupdater.remote_targets_from_json(raw={"targets": settings})
        with patch.object(rupdater, "load_remote_targets", return_value=targets):
            with self.assertRaisesRegex(ValueError, "same installation"):
                rupdater.configured_targets(target_names=[], target_file=Path("targets.json"))
            self.assertEqual(
                rupdater.configured_targets(target_names=["second"], target_file=Path("targets.json")),
                [targets["second"]],
            )

    def test_configured_targets_rejects_unknown_names_with_available_names(self) -> None:
        targets = rupdater.remote_targets_from_json(raw={"targets": _target_settings("reina")})
        with patch.object(rupdater, "load_remote_targets", return_value=targets):
            with self.assertRaisesRegex(ValueError, "Unknown targets: missing.*Configured targets: reina"):
                rupdater.configured_targets(target_names=["missing"], target_file=Path("targets.json"))

    def test_cli_accepts_configured_names_without_a_fixed_target_list(self) -> None:
        for names in ([], ["future-node"]):
            with self.subTest(names=names), patch("sys.argv", ["rupdater.py", *names, "--check"]):
                args = rupdater.parse_args()
                self.assertEqual(args.targets, names)
                self.assertTrue(args.check)

    def test_parse_changed_python_files_returns_modified_and_untracked_paths(self) -> None:
        files = rupdater.parse_changed_python_files(" M main.py\0?? apps/_app.py\0")

        self.assertEqual(files, [Path("main.py"), Path("apps/_app.py")])

    def test_parse_changed_python_files_ignores_deleted_entries(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "no changed Python files"):
            rupdater.parse_changed_python_files(" D old_file.py\0")

    def test_parse_changed_python_files_ignores_non_python_entries(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "no changed Python files"):
            rupdater.parse_changed_python_files(" M remote_nodes.json\0?? resources/icon/root.jpg\0")

    def test_parse_changed_python_plan_tracks_deleted_python_files(self) -> None:
        plan = rupdater.parse_changed_python_plan(" D old_file.py\0 M main.py\0")

        self.assertEqual(plan.write_files, (Path("main.py"),))
        self.assertEqual(plan.delete_files, (Path("old_file.py"),))

    def test_parse_changed_python_plan_tracks_renamed_python_files(self) -> None:
        plan = rupdater.parse_changed_python_plan("R  main.py\0old_name.py\0")

        self.assertEqual(plan.write_files, (Path("main.py"),))
        self.assertEqual(plan.delete_files, (Path("old_name.py"),))

    def test_git_paths_preserve_unicode_quotes_whitespace_and_newlines(self) -> None:
        names = ('日本語.py', 'a "quoted" name.py', 'line\nbreak.py', ' name.py ')
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            for name in names:
                (Path(directory) / name).touch()
            tracked = rupdater.parse_tracked_project_files("".join(f"100644 abc 0\t{name}\0" for name in names))
            plan = rupdater.parse_changed_python_plan("".join(f"?? {name}\0" for name in names[:-1]))

        self.assertEqual(tracked, [Path(name) for name in names])
        self.assertEqual(plan.write_files, tuple(Path(name) for name in names[:-1]))

    def test_tracked_file_selection_rejects_unresolved_index_entries(self) -> None:
        for parse in (rupdater.parse_tracked_python_files, rupdater.parse_tracked_project_files):
            with self.subTest(parse=parse), self.assertRaisesRegex(ValueError, "merge conflicts"):
                parse("100644 abc 2\tconflicted.py\0")

    def test_git_renames_do_not_delete_paths_written_by_other_renames(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            for name in ("first.py", "second.py"):
                (Path(directory) / name).touch()
            plan = rupdater.parse_changed_python_plan("R  first.py\0second.py\0R  second.py\0first.py\0")

        self.assertEqual(plan.write_files, (Path("first.py"), Path("second.py")))
        self.assertEqual(plan.delete_files, ())

    def test_git_copies_preserve_the_original_and_malformed_records_fail(self) -> None:
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            (Path(directory) / "copy.py").touch()
            plan = rupdater.parse_changed_python_plan("C  copy.py\0original.py\0")
        self.assertEqual(plan.delete_files, ())
        for status in ("R  copy.py\0", "broken\0", "UU conflicted.py\0", "AA conflicted.py\0"):
            with self.subTest(status=status), self.assertRaises(ValueError):
                rupdater.parse_changed_python_plan(status)

    def test_sync_paths_reject_traversal_absolute_names_and_symlink_sources(self) -> None:
        target = rupdater.remote_targets_from_json(raw={"targets": _target_settings("node")})["node"]
        for name in ("../file.py", "/tmp/file.py", ".", "nul\0.py"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "safe project-relative"):
                rupdater.remote_file_path(target, Path(name))
            with self.subTest(deletion=name), self.assertRaises(ValueError):
                rupdater.SyncPlan(write_files=(), delete_files=(Path(name),))
        with TemporaryDirectory() as directory, patch.object(rupdater, "REPO_ROOT", Path(directory)):
            root = Path(directory)
            (root / "real.py").touch()
            (root / "link.py").symlink_to(root / "real.py")
            with self.assertRaisesRegex(ValueError, "regular file"):
                rupdater.build_sync_archive([Path("link.py")])

    def test_failed_session_open_cleans_up_without_hiding_the_connection_error(self) -> None:
        target = rupdater.remote_targets_from_json(raw={"targets": _target_settings("node")})["node"]
        with TemporaryDirectory() as directory:
            control_directory = Path(directory)
            control_path = rupdater.ssh_control_path(target, control_directory)

            def fail_open(_target: rupdater.RemoteTarget, path: Path) -> None:
                path.touch()
                raise RuntimeError("Connection failed")

            with (
                patch.object(rupdater, "open_ssh_master", side_effect=fail_open),
                patch.object(rupdater, "run_checked", side_effect=OSError("Cleanup failed")),
                patch("sys.stderr", new_callable=io.StringIO),
                self.assertRaisesRegex(RuntimeError, "Connection failed"),
            ):
                rupdater.open_remote_session(target, control_directory)
            self.assertFalse(control_path.exists())

    def test_validate_rejects_unsafe_remote_root(self) -> None:
        target = rupdater.RemoteTarget(
            name="wakusei",
            host="wakusei.apasz.com",
            user="bot",
            password=None,
            remote_root=PurePosixPath("/"),
        )

        with self.assertRaisesRegex(ValueError, "non-root absolute path"):
            target.validate()

    def test_status_failure_does_not_skip_ssh_cleanup(self) -> None:
        target = rupdater.remote_targets_from_json(raw={"targets": _target_settings("node")})["node"]
        session = rupdater.RemoteSession(target, Path("/tmp/yukibot-status-failure.ssh"))
        with (
            patch.object(rupdater, "_set_stage", side_effect=OSError("status display unavailable")),
            patch.object(rupdater, "close_ssh_master") as close,
            self.assertRaisesRegex(OSError, "status display unavailable"),
        ):
            rupdater.close_remote_session(session)
        close.assert_called_once_with(target, session.control_path)

    def test_remote_targets_from_json_reads_all_target_settings(self) -> None:
        target_settings = _target_settings("wakusei", "kousei", "portal")
        target_settings["portal"]["password"] = " password "
        target_settings["wakusei"]["restart_phase"] = "first"
        target_settings["portal"]["restart_phase"] = "last"

        targets = rupdater.remote_targets_from_json(raw={"targets": target_settings})

        self.assertEqual(targets["portal"].user, "bot")
        self.assertEqual(targets["portal"].password, " password ")
        self.assertIsNone(targets["wakusei"].password)
        self.assertEqual(targets["kousei"].remote_root, PurePosixPath("/srv/kousei"))
        self.assertIs(targets["wakusei"].restart_phase, rupdater.RestartPhase.FIRST)
        self.assertIs(targets["kousei"].restart_phase, rupdater.RestartPhase.NORMAL)
        self.assertIs(targets["portal"].restart_phase, rupdater.RestartPhase.LAST)

    def test_load_remote_targets_reads_json_file(self) -> None:
        target_settings = _target_settings("wakusei", "kousei", "portal")
        with TemporaryDirectory() as temporary_directory:
            target_file = Path(temporary_directory) / "targets.json"
            target_file.write_text(json.dumps({"targets": target_settings}), encoding="utf-8")
            target_file.chmod(0o600)

            targets = rupdater.load_remote_targets(target_file=target_file)

        self.assertEqual(targets["portal"].host, "portal.example.com")

    @unittest.skipIf(os.name == "nt", "Unix permissions are not available on Windows.")
    def test_load_remote_targets_rejects_group_or_world_readable_configuration(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            target_file = Path(temporary_directory) / "targets.json"
            target_file.write_text("{}", encoding="utf-8")

            with self.assertRaisesRegex(PermissionError, "chmod 600"):
                rupdater.load_remote_targets(target_file=target_file)

    def test_remote_targets_need_no_fixed_set_of_profiles_or_deployments(self) -> None:
        targets = rupdater.remote_targets_from_json(raw={"targets": _target_settings("reina")})

        self.assertEqual(list(targets), ["reina"])

    def test_remote_targets_rejects_invalid_configuration_shapes_and_unknown_fields(self) -> None:
        for raw in (None, [], {}, {"targets": []}, {"targets": {}}, {"targets": {"node": None}}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                rupdater.remote_targets_from_json(raw=raw)
        target_settings = _target_settings("node")
        with self.assertRaisesRegex(ValueError, "unknown fields: typo"):
            rupdater.remote_targets_from_json(raw={"targets": target_settings, "typo": True})
        target_settings["node"]["restart_phsae"] = "last"
        with self.assertRaisesRegex(ValueError, "unknown fields: restart_phsae"):
            rupdater.remote_targets_from_json(raw={"targets": target_settings})

    def test_remote_targets_rejects_invalid_or_noncanonical_names(self) -> None:
        for name in ("", "../node", "node_name", "1node", "Node", " node "):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "target names"):
                rupdater.remote_targets_from_json(raw={"targets": _target_settings(name)})

    def test_remote_targets_rejects_invalid_fields(self) -> None:
        invalid_values: dict[str, tuple[object, ...]] = {
            "host": (None, False, "", " ", "a b", "node\0host", "user@host"),
            "user": (None, False, "", " ", "-oProxyCommand=bad", "a b", "user\0name"),
            "remote_root": (None, False, "", "/", "//", "relative", "/srv/../", "/srv/\0"),
            "restart_command": (None, False, "", " ", "restart\0"),
            "password": (False, "", " ", "password\0"),
            "restart_phase": (None, False, "", "middle"),
        }
        for field, values in invalid_values.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, field):
                    target_settings = _target_settings("node")
                    target_settings["node"][field] = value
                    rupdater.remote_targets_from_json(raw={"targets": target_settings})

    def test_load_remote_targets_rejects_duplicate_target_names_and_fields(self) -> None:
        for raw in ('{"targets": {"node": {}, "node": {}}}', '{"targets": {"node": {"host": "a", "host": "b"}}}'):
            with self.subTest(raw=raw), TemporaryDirectory() as directory:
                target_file = Path(directory) / "targets.json"
                target_file.write_text(raw, encoding="utf-8")
                target_file.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                    rupdater.load_remote_targets(target_file=target_file)

    def test_validate_accepts_configured_values(self) -> None:
        target = rupdater.RemoteTarget(
            name="kousei",
            host="kousei.apasz.com",
            user="bot",
            password="secret",
            remote_root=PurePosixPath("/srv/yukibot"),
            restart_command="systemctl --user restart yukibot",
        )

        target.validate()

    def test_dry_run_report_path_uses_target_names(self) -> None:
        report_path = rupdater.dry_run_report_path()

        self.assertEqual(report_path.name, "update_remotes_dry.txt")

    def test_remote_file_path_joins_relative_path(self) -> None:
        target = rupdater.RemoteTarget(
            name="wakusei",
            host="wakusei.apasz.com",
            user="bot",
            password="secret",
            remote_root=PurePosixPath("/srv/yukibot"),
        )

        remote_path = rupdater.remote_file_path(target, Path("apps/_app.py"))

        self.assertEqual(remote_path, PurePosixPath("/srv/yukibot/apps/_app.py"))

    def test_remote_command_path_is_absolute(self) -> None:
        self.assertEqual(rupdater.REMOTE_MKDIR_PATH, "/bin/mkdir")
        self.assertEqual(rupdater.REMOTE_CAT_PATH, "/bin/cat")
        self.assertEqual(rupdater.REMOTE_SH_PATH, "/bin/sh")

    def test_remote_path_starts_with_common_user_bin_dirs(self) -> None:
        self.assertIn(
            'export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:/usr/bin:/bin${PATH:+:$PATH}"; ',
            rupdater.build_remote_environment_command(),
        )

    def test_build_remote_shell_command_quotes_script_for_ssh(self) -> None:
        command = rupdater.build_remote_shell_command(
            'export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:/usr/bin:/bin${PATH:+:$PATH}"; command -v uv'
        )

        self.assertEqual(
            command,
            "/bin/sh -c 'export PATH=\"$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:/usr/bin:/bin${PATH:+:$PATH}\"; command -v uv'",
        )

    def test_build_remote_project_command_runs_from_target_root(self) -> None:
        with TemporaryDirectory(prefix="bot's project ") as directory:
            target = rupdater.RemoteTarget("wakusei", "example.invalid", "bot", None, PurePosixPath(directory))
            command = rupdater.build_remote_project_command(
                target, 'printf "%s" "$PWD/$UV_PROJECT_ENVIRONMENT"; test -z "${UV_PROJECT-}${UV_WORKING_DIR-}${UV_PYTHON-}"',
            )
            result = subprocess.run(
                [rupdater.REMOTE_SH_PATH, "-c", command], check=True, text=True, capture_output=True,
                env={"UV_PROJECT": "/other", "UV_WORKING_DIR": "/other", "UV_PROJECT_ENVIRONMENT": "/other/venv", "UV_PYTHON": "3.13"},
            )
            self.assertEqual(result.stdout, f"{directory}/.venv")

    def test_build_pending_restart_kind_write_command_writes_update_restart_sentinel(self) -> None:
        command = rupdater.build_pending_restart_kind_write_command(RestartKind.UPDATE_BOT)

        self.assertEqual(command, """printf '%s\\n' '{"kind": "update_bot"}' > pending_restart_type_sentinel.json""")

    def test_build_pending_restart_kind_write_command_rejects_voice_restart_kind(self) -> None:
        with self.assertRaisesRegex(ValueError, "not a process restart kind"):
            rupdater.build_pending_restart_kind_write_command(RestartKind.MANUAL_VOICE)

    def test_build_remote_restart_command_sets_update_restart_kind_before_restart(self) -> None:
        target = rupdater.RemoteTarget(
            name="wakusei",
            host="wakusei.apasz.com",
            user="bot",
            password="secret",
            remote_root=PurePosixPath("/srv/yukibot"),
            restart_command="systemctl --user restart yukibot",
        )

        command = rupdater.build_remote_project_command(target, rupdater.build_remote_restart_command(target))

        self.assertEqual(
            command,
            f"{rupdater.build_remote_environment_command()}"
            "cd /srv/yukibot && {\nuv run --no-sync python -c 'from rupdater import prepare_restart_auto_start_apps; "
            "prepare_restart_auto_start_apps(enabled=True)' && "
            """printf '%s\\n' '{"kind": "update_bot"}' > """
            "pending_restart_type_sentinel.json && {\nsystemctl --user restart yukibot\n}\n}",
        )

        opt_out_command = rupdater.build_remote_restart_command(target, auto_restart_apps=False)
        self.assertIn("prepare_restart_auto_start_apps(enabled=False)", opt_out_command)
        self.assertTrue(opt_out_command.endswith("&& {\nsystemctl --user restart yukibot\n}"))

    def test_failed_app_capture_prevents_service_restart_and_restart_sentinel(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            uv = root / "uv"
            uv.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            uv.chmod(0o700)
            target = rupdater.RemoteTarget(
                name="wakusei",
                host="example.invalid",
                user="bot",
                password=None,
                remote_root=PurePosixPath(root.as_posix()),
                restart_command="printf first > service-first; printf restarted > service-restarted",
            )

            result = subprocess.run(
                [rupdater.REMOTE_SH_PATH, "-c", rupdater.build_remote_restart_command(target)],
                cwd=root,
                env={**os.environ, "PATH": root.as_posix()},
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / "service-first").exists())
            self.assertFalse((root / "service-restarted").exists())
            self.assertFalse((root / rupdater.PENDING_PROCESS_RESTART_KIND_PATH).exists())

    def test_missing_project_directory_prevents_every_command_in_a_script(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "command-ran"
            target = rupdater.RemoteTarget(
                name="wakusei", host="example.invalid", user="bot", password=None,
                remote_root=PurePosixPath((root / "missing").as_posix()),
            )
            command = rupdater.build_remote_project_command(
                target, f":; printf ran > {shlex.quote(marker.as_posix())}",
            )

            result = subprocess.run(
                [rupdater.REMOTE_SH_PATH, "-c", command],
                cwd=root, check=False, capture_output=True, text=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(marker.exists())

    def _local_session(self) -> tuple[Path, rupdater.RemoteSession]:
        """Exercise the deployment shell scripts in a disposable project without SSH."""
        root = Path(self.enterContext(TemporaryDirectory(prefix="node's project ")))
        target = rupdater.RemoteTarget("node", "example.invalid", "bot", None, PurePosixPath(root))

        def local_shell(_session: rupdater.RemoteSession, command: str) -> list[str]:
            return [rupdater.REMOTE_SH_PATH, "-c", command]

        self.enterContext(patch.object(rupdater, "ssh_shell_command", side_effect=local_shell))
        return root, rupdater.RemoteSession(target, root / "test.socket")

    def test_metadata_read_distinguishes_missing_invalid_and_mismatched_manifests(self) -> None:
        root, session = self._local_session()
        self.assertIsNone(rupdater.read_deployment_metadata(session))
        path = root / rupdater.DEPLOYMENT_METADATA_RELATIVE_PATH
        path.parent.touch()
        with self.assertRaises(subprocess.CalledProcessError):
            rupdater.read_deployment_metadata(session)
        path.parent.unlink()
        path.parent.mkdir()
        path.touch()
        with self.assertRaises(subprocess.CalledProcessError):
            rupdater.read_deployment_metadata(session)
        for invalid in ("  ", "{invalid"):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "valid JSON"):
                path.write_text(invalid)
                rupdater.read_deployment_metadata(session)
        other = DeploymentMetadata(revision="abcdef123456", deployed_at=datetime.now(timezone.utc), target_name="other")
        path.write_text(other.to_json())
        with self.assertRaisesRegex(ValueError, "does not match"):
            rupdater.read_deployment_metadata(session)

    def test_large_manifest_round_trip_and_failed_atomic_replacement(self) -> None:
        root, session = self._local_session()
        path = root / rupdater.DEPLOYMENT_METADATA_RELATIVE_PATH
        metadata = DeploymentMetadata(
            revision="abcdef123456", deployed_at=datetime.now(timezone.utc), target_name=session.target.name,
            source_paths=tuple(PurePosixPath(f"frontend/dist/assets/chunk-{index:04d}.js") for index in range(4000)),
        )
        rupdater.write_deployment_metadata(session, metadata)
        self.assertEqual(rupdater.read_deployment_metadata(session), metadata)
        previous = path.read_bytes()
        for command in ("REMOTE_MV_PATH", "REMOTE_CAT_PATH"):
            with self.subTest(command=command), patch.object(rupdater, command, "/bin/false"):
                with self.assertRaises(subprocess.CalledProcessError):
                    rupdater.write_deployment_metadata(session, replace(metadata, revision="123456abcdef"))
                self.assertEqual(path.read_bytes(), previous)
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_deletion_requires_the_complete_list_and_preserves_literal_paths(self) -> None:
        root, session = self._local_session()
        names = [Path("first"), Path("-option"), Path("two words"), Path("line\nbreak"), Path("引用'*.py")]
        keep = root / "keep.py"
        keep.touch()
        for name in names:
            (root / name).touch()
        with patch.object(rupdater, "run_remote_shell") as send:
            rupdater.delete_remote_files(session, names)
        truncated = send.call_args.kwargs["stdin_bytes"][:-2]
        result = subprocess.run(
            [rupdater.REMOTE_SH_PATH, "-c", send.call_args.args[1]], input=truncated, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"Incomplete deployment payload", result.stderr)
        self.assertTrue(all((root / name).exists() for name in names))
        rupdater.delete_remote_files(session, names)
        self.assertTrue(keep.exists())
        self.assertFalse(any((root / name).exists() for name in names))
        self.assertFalse(list((root / ".yukibot").iterdir()))

    def test_stale_deployment_files_only_returns_paths_from_the_previous_manifest(self) -> None:
        deployed_at = datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc)
        previous = DeploymentMetadata(
            revision="abcdef123456",
            deployed_at=deployed_at,
            target_name="portal",
            source_paths=(PurePosixPath("old_module.py"), PurePosixPath("shared.py")),
        )
        current = DeploymentMetadata(
            revision="123456abcdef",
            deployed_at=deployed_at,
            target_name="portal",
            source_paths=(PurePosixPath("new_module.py"), PurePosixPath("shared.py")),
        )

        stale_files = rupdater.stale_deployment_files(previous=previous, current=current)

        self.assertEqual(stale_files, [Path("old_module.py")])

    def test_ssh_connection_options_support_ssh_agent_authentication(self) -> None:
        options = rupdater.ssh_connection_options(control_path=Path("/tmp/yukibot.ssh"), use_password=False)

        self.assertNotIn("PreferredAuthentications=password", options)
        self.assertNotIn("PubkeyAuthentication=no", options)
        self.assertIn("BatchMode=yes", options)
        self.assertIn("ControlPersist=yes", options)

    def test_all_remote_commands_retain_authentication_when_the_master_is_unavailable(self) -> None:
        for password in (None, "configured-password"):
            with self.subTest(password_authentication=password is not None):
                target = rupdater.RemoteTarget(
                    "node", "example.invalid", "bot", password, PurePosixPath("/srv/yukibot"),
                    restart_command="true",
                )
                session = rupdater.RemoteSession(target, Path("/tmp/nonexistent-yukibot-master.ssh"))
                with (
                    patch.object(rupdater, "run_checked") as checked,
                    patch.object(rupdater, "run_captured", return_value="uv 0.10.4") as captured,
                ):
                    rupdater.open_ssh_master(target, session.control_path)
                    rupdater.sync_files(session, b"archive")
                    rupdater.delete_remote_files(session, [Path("old.py")])
                    rupdater.run_remote_project_command(session, "true")
                    rupdater.run_remote_shell_captured(session, "true")
                    self.assertEqual(rupdater.check_remote_tools(session), (0, 10, 4))
                    rupdater.restart_remote(session)
                commands = [*checked.call_args_list, *captured.call_args_list]
                self.assertEqual(len(commands), 7)
                for invocation in commands:
                    command = invocation.args[0]
                    self.assertEqual(invocation.kwargs["password"], password)
                    self.assertIn(f"ControlPath={session.control_path}", command)
                    self.assertEqual("BatchMode=yes" in command, password is None)
                    if password is None:
                        self.assertEqual(command[0], "ssh")
                    else:
                        self.assertEqual(command[:3], ["sshpass", "-e", "ssh"])
                        self.assertIn("PreferredAuthentications=password", command)
                        self.assertNotIn(password, " ".join(command))

    def test_build_remote_command_path_check_command_fails_loudly_when_missing(self) -> None:
        command = rupdater.build_remote_command_path_check_command(rupdater.REMOTE_TAR_PATH)

        self.assertEqual(
            command,
            "[ -x /usr/bin/tar ] || { echo 'Required remote command is missing or not executable: /usr/bin/tar' >&2; exit 1; }",
        )

    def test_build_remote_program_check_command_fails_loudly_when_missing(self) -> None:
        command = rupdater.build_remote_program_check_command("uv")

        self.assertEqual(
            command,
            "command -v uv >/dev/null 2>&1 || { echo 'Required program not found on remote PATH: uv' >&2; exit 1; }",
        )

    def test_ssh_control_path_is_target_specific(self) -> None:
        targets = rupdater.remote_targets_from_json(raw={"targets": _target_settings("wakusei", "node-" + "a" * 200)})
        directory = Path("/tmp/yukibot-ssh-test")
        paths = [rupdater.ssh_control_path(target, directory) for target in targets.values()]

        self.assertNotEqual(*paths)
        for path in paths:
            self.assertEqual(path.parent, directory)
            self.assertLess(len(path.as_posix().encode()), 90)

    def test_ordered_restart_targets_puts_yuki_first_and_portal_last(self) -> None:
        settings = _target_settings("web", "erin", "reina", "yuki")
        settings["yuki"]["restart_phase"] = "first"
        settings["web"]["restart_phase"] = "last"
        targets = rupdater.remote_targets_from_json(raw={"targets": settings})

        ordered = rupdater.ordered_restart_targets(list(targets.values()))

        self.assertEqual(
            [target.name for target in ordered],
            ["yuki", "erin", "reina", "web"],
        )
        subset = rupdater.ordered_restart_targets([targets["web"], targets["reina"]])
        self.assertEqual([target.name for target in subset], ["reina", "web"])



if __name__ == "__main__":
    unittest.main()
