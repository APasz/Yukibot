"""Validated metadata describing a deployed Yukibot revision."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Final, cast

DEPLOYMENT_METADATA_RELATIVE_PATH: Final = PurePosixPath(".yukibot/deployment.json")
PENDING_DEPLOYMENT_RELATIVE_PATH: Final = DEPLOYMENT_METADATA_RELATIVE_PATH.with_suffix(".pending.json")
TRAINING_VIDEO_RELATIVE_PATH: Final = PurePosixPath("resources/videos/RickRoll.mp4")
DEPLOYMENT_METADATA_SCHEMA_VERSION: Final[int] = 1
_COMMIT_SHA_PATTERN: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{7,40}")
_TARGET_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"[a-z][a-z0-9-]*")


def unique_json_object(items: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous identities and inventories in target settings and manifests."""
    result: dict[str, object] = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"Deployment data contains duplicate JSON key: {key!r}.")
        result[key] = value
    return result


def parse_deployment_revision(raw: str) -> str:
    """Normalise and validate a Git commit SHA used as deployment identity."""
    value: str = raw.strip().lower()
    if not _COMMIT_SHA_PATTERN.fullmatch(value):
        raise ValueError("Deployment revisions must be a 7-40 character hexadecimal Git commit SHA.")
    return value


def parse_optional_deployment_revision(raw: str | None) -> str | None:
    if raw is None:
        return None
    return parse_deployment_revision(raw)


def parse_deployment_target_name(raw: str) -> str:
    """Normalise and validate an installation's deployment identity."""
    value = raw.strip().lower()
    if not _TARGET_NAME_PATTERN.fullmatch(value):
        raise ValueError("Deployment target names must use lowercase letters, numbers, and hyphens.")
    return value


def parse_deployment_source_path(raw: str | PurePosixPath) -> PurePosixPath:
    """Reject paths that cannot safely name a deployed project file."""
    path = PurePosixPath(raw) if isinstance(raw, str) else raw
    if path.is_absolute() or not path.parts or ".." in path.parts or "\0" in path.as_posix():
        raise ValueError("Deployment source paths must be safe project-relative paths.")
    if path in (DEPLOYMENT_METADATA_RELATIVE_PATH, PENDING_DEPLOYMENT_RELATIVE_PATH):
        raise ValueError("Deployment manifests cannot be deployed as source files.")
    return path


@dataclass(frozen=True, slots=True)
class DeploymentMetadata:
    revision: str
    deployed_at: datetime
    target_name: str
    version: str | None = None
    source_paths: tuple[PurePosixPath, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "revision", parse_deployment_revision(self.revision))

        if self.deployed_at.tzinfo is None:
            raise ValueError("Deployment timestamps must include a timezone.")
        object.__setattr__(self, "deployed_at", self.deployed_at.astimezone(timezone.utc))

        object.__setattr__(self, "target_name", parse_deployment_target_name(self.target_name))

        if self.version is not None:
            version: str = self.version.strip()
            if not version:
                raise ValueError("Deployment versions must not be blank when provided.")
            object.__setattr__(self, "version", version)

        for source_path in self.source_paths:
            parse_deployment_source_path(source_path)
        if len(set(self.source_paths)) != len(self.source_paths):
            raise ValueError("Deployment source paths must not contain duplicates.")
        object.__setattr__(self, "source_paths", tuple(sorted(self.source_paths, key=PurePosixPath.as_posix)))

    def to_json(self) -> str:
        return json.dumps(
            {
                "deployed_at": self.deployed_at.isoformat().replace("+00:00", "Z"),
                "revision": self.revision,
                "schema_version": DEPLOYMENT_METADATA_SCHEMA_VERSION,
                "source_paths": [path.as_posix() for path in self.source_paths],
                "target_name": self.target_name,
                "version": self.version,
            },
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, raw: str) -> "DeploymentMetadata":
        try:
            payload = cast(object, json.loads(raw, object_pairs_hook=unique_json_object))
        except json.JSONDecodeError as xcp:
            raise ValueError("Deployment metadata must contain valid JSON.") from xcp
        if not isinstance(payload, dict):
            raise ValueError("Deployment metadata must be a JSON object.")
        settings = cast(dict[str, object], payload)
        schema_version = settings.get("schema_version")
        if type(schema_version) is not int or schema_version != DEPLOYMENT_METADATA_SCHEMA_VERSION:
            raise ValueError(f"Unsupported deployment metadata schema: {schema_version!r}.")

        revision = settings.get("revision")
        deployed_at = settings.get("deployed_at")
        target_name = settings.get("target_name")
        version = settings.get("version")
        source_paths = settings.get("source_paths", [])
        if not isinstance(revision, str):
            raise ValueError("Deployment metadata revision must be a string.")
        if not isinstance(deployed_at, str):
            raise ValueError("Deployment metadata deployed_at must be a string.")
        if not isinstance(target_name, str):
            raise ValueError("Deployment metadata target_name must be a string.")
        if version is not None and not isinstance(version, str):
            raise ValueError("Deployment metadata version must be a string or null.")
        if not isinstance(source_paths, list):
            raise ValueError("Deployment metadata source_paths must be a list of strings.")
        parsed_paths: list[PurePosixPath] = []
        for path in cast(list[object], source_paths):
            if not isinstance(path, str):
                raise ValueError("Deployment metadata source_paths must be a list of strings.")
            parsed_paths.append(PurePosixPath(path))
        try:
            parsed_deployed_at: datetime = datetime.fromisoformat(deployed_at.replace("Z", "+00:00"))
        except ValueError as xcp:
            raise ValueError("Deployment metadata deployed_at must be an ISO-8601 timestamp.") from xcp
        return cls(
            revision=revision,
            deployed_at=parsed_deployed_at,
            target_name=target_name,
            version=version,
            source_paths=tuple(parsed_paths),
        )


def load_deployment_metadata(*, project_root: Path) -> DeploymentMetadata | None:
    """Observe atomic promotions without reparsing the source inventory on every request."""
    path = project_root.absolute() / DEPLOYMENT_METADATA_RELATIVE_PATH
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return _read_manifest(path, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)


@lru_cache(maxsize=1)
def _read_manifest(
    path: Path, _device: int, _inode: int, _modified_ns: int, _changed_ns: int, _size: int,
) -> DeploymentMetadata:
    return DeploymentMetadata.from_json(path.read_text(encoding="utf-8"))
