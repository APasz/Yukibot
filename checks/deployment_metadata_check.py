from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from deployment_metadata import (
    DEPLOYMENT_METADATA_RELATIVE_PATH,
    PENDING_DEPLOYMENT_RELATIVE_PATH,
    DeploymentMetadata,
    load_deployment_metadata,
    parse_deployment_source_path,
)


class DeploymentMetadataTests(unittest.TestCase):
    def test_metadata_normalises_revision_target_and_timestamp(self) -> None:
        metadata = DeploymentMetadata(
            revision=" ABCDEF123456 ",
            deployed_at=datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc),
            target_name=" Portal ",
            version=" v2026.07.31.1 ",
        )

        self.assertEqual(metadata.revision, "abcdef123456")
        self.assertEqual(metadata.target_name, "portal")
        self.assertEqual(metadata.version, "v2026.07.31.1")
        self.assertEqual(metadata.deployed_at, datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc))

    def test_metadata_round_trip_preserves_values(self) -> None:
        metadata = DeploymentMetadata(
            revision="abcdef123456",
            deployed_at=datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc),
            target_name="portal",
        )

        self.assertEqual(DeploymentMetadata.from_json(metadata.to_json()), metadata)

    def test_metadata_rejects_naive_timestamps(self) -> None:
        with self.assertRaisesRegex(ValueError, "include a timezone"):
            DeploymentMetadata(
                revision="abcdef123456",
                deployed_at=datetime(2026, 7, 31, 4, 30),
                target_name="portal",
            )

    def test_metadata_rejects_unsafe_source_paths(self) -> None:
        for name in ("../source.py", "/source.py", ".", "nul\0.py"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "safe project-relative"):
                DeploymentMetadata(
                    revision="abcdef123456",
                    deployed_at=datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc),
                    target_name="node",
                    source_paths=(PurePosixPath(name),),
                )

    def test_metadata_schema_requires_an_integer(self) -> None:
        for version in (True, 1.0, "1"):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "schema"):
                DeploymentMetadata.from_json(json.dumps({"schema_version": version}))

    def test_legacy_manifest_can_omit_inventory_but_cannot_repeat_keys(self) -> None:
        raw = '{"schema_version":1,"target_name":"node","deployed_at":"2026-07-31T04:30:00Z","revision":"abcdef1"}'
        self.assertEqual(DeploymentMetadata.from_json(raw).source_paths, ())
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            DeploymentMetadata.from_json(raw[:-1] + ',"revision":"1234567"}')

    def test_manifests_cannot_be_written_or_deleted_as_sources(self) -> None:
        for path in (DEPLOYMENT_METADATA_RELATIVE_PATH, PENDING_DEPLOYMENT_RELATIVE_PATH):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "manifests"):
                parse_deployment_source_path(f"./{path}")

    def test_cache_observes_in_place_restore_with_original_timestamp_and_size(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / DEPLOYMENT_METADATA_RELATIVE_PATH
            path.parent.mkdir()
            initial = DeploymentMetadata("abcdef1", datetime.now(timezone.utc), "node")
            path.write_text(initial.to_json())
            stamp = path.stat()
            self.assertEqual(load_deployment_metadata(project_root=root), initial)
            path.write_text(initial.to_json().replace("abcdef1", "1234567"))
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertNotEqual(load_deployment_metadata(project_root=root), initial)

    def test_load_metadata_returns_none_when_not_deployed(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            metadata = load_deployment_metadata(project_root=Path(temporary_directory))

        self.assertIsNone(metadata)

    def test_load_metadata_reads_deployment_file(self) -> None:
        expected = DeploymentMetadata(
            revision="abcdef123456",
            deployed_at=datetime(2026, 7, 31, 4, 30, tzinfo=timezone.utc),
            target_name="portal",
            version="v2026.07.31.1",
        )
        with TemporaryDirectory() as temporary_directory:
            project_root = Path(temporary_directory)
            metadata_path = project_root / DEPLOYMENT_METADATA_RELATIVE_PATH
            metadata_path.parent.mkdir()
            metadata_path.write_text(expected.to_json(), encoding="utf-8")

            metadata = load_deployment_metadata(project_root=project_root)

        self.assertEqual(metadata, expected)


if __name__ == "__main__":
    unittest.main()
