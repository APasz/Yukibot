"""Factorio Mod Portal metadata, dependency planning and verified downloads."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import operator
import re
from collections import deque
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Self
from urllib.parse import unquote

import aiohttp
import httpx
from modmux import Muxer
from modmux.models import ModID, Provider
from modmux.modmux_errors import ModMuxError, NotFound
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

import config
from _async_utils import run_blocking_owned
from _file import SPACE_CHECK_INTERVAL_BYTES, require_free_disk_space
from apps._app import App
from apps._install_types import AppInstallInput
from apps._mod_models import (
    FACTORIO_PORTAL_HOST,
    KnownModPageProvider,
    ModPlacement,
    ModType,
    factorio_mod_url,
    known_mod_page_provider_for_url,
)
from apps._mod_workspace import (
    FACTORIO_MOD_ID,
    FACTORIO_MOD_VERSION,
    FactorioDependency,
    FactorioModAction as Action,
    FactorioModChange,
    FactorioModId,
    FactorioModPlan,
    FactorioModVersion,
    FactorioModVersions,
    FactorioRequirement,
    FactorioVersion,
    VersionOperator,
    factorio_link_id,
)
from apps.factorio import (
    FACTORIO_MOD_LIST,
    FactorioModList,
    Mod_Factorio,
    _factorio_mod_metadata_from_archive,
    factorio_server_settings_path,
)
from apps.factorio.installation import read_factorio_install_credentials
from apps.factorio.releases import _parse_factorio_version_text

log = logging.getLogger(__name__)

_PORTAL = f"https://{FACTORIO_PORTAL_HOST}"
_TIMEOUT = httpx.Timeout(connect=30, read=300, write=30, pool=30)
_DOWNLOAD_CHUNK = 256 * 1024
_DEFAULT_SERIES = "0.12"
_DOWNLOAD_LIMIT_ERROR = "The selected downloads exceed the mod upload limit."
_OPERATORS = "|".join(sorted(VersionOperator, key=len, reverse=True))
_DEPENDENCY = re.compile(
    rf"(?P<prefix>\(\?\)|[?!+~])?\s*(?P<id>{FACTORIO_MOD_ID})"
    rf"(?:\s*(?P<operator>{_OPERATORS})\s*(?P<version>{FACTORIO_MOD_VERSION}))?"
)
_COMPARE = {
    VersionOperator.LT: operator.lt,
    VersionOperator.LE: operator.le,
    VersionOperator.EQ: operator.eq,
    VersionOperator.GE: operator.ge,
    VersionOperator.GT: operator.gt,
}


class PortalError(RuntimeError):
    """A safe description of a failed upstream operation."""


@lru_cache
def _version(text: str) -> tuple[int, ...]:
    parts = _parse_factorio_version_text(text, label="Mod version")
    return parts + (0,) * (3 - len(parts))


def _matches(version: str, requirements: tuple[FactorioRequirement, ...]) -> bool:
    return all(
        _COMPARE[requirement.operator](_version(version), _version(requirement.version))
        for requirement in requirements if requirement.operator and requirement.version
    )


class _Info(BaseModel, frozen=True):
    factorio_version: str = _DEFAULT_SERIES
    dependencies: tuple[str, ...] = ("base",)


class Release(BaseModel, frozen=True):
    """A private release record. Only the node receives the download path and checksum."""

    version: FactorioVersion
    file_name: str
    released_at: str | None = None
    info_json: _Info
    sha1: str = Field(pattern=r"^[a-fA-F0-9]{40}$")
    download_url: str

    @field_validator("file_name")
    @classmethod
    def archive_name(cls, name: str) -> str:
        if Path(name).name != name or "\\" in name or "\0" in name or not name.endswith(".zip"):
            raise ValueError("Expected a Factorio ZIP file name.")
        return name

    def option(self) -> FactorioModVersion:
        return FactorioModVersion(
            version=self.version, file_name=self.file_name, released_at=self.released_at,
            factorio_version=self.info_json.factorio_version,
        )


class _Project(BaseModel, frozen=True):
    name: FactorioModId
    title: str | None = None
    releases: tuple[Release, ...]

    @model_validator(mode="after")
    def validate_downloads(self) -> Self:
        """Only send credentials to the selected project's download endpoint."""
        for release in self.releases:
            folder, _, token = unquote(release.download_url).rpartition("/")
            if folder != f"/download/{self.name}" or not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", token):
                raise ValueError("Invalid portal download path.")
        return self


@dataclass(frozen=True, slots=True)
class Installed:
    title: str
    version: str | None
    dependencies: tuple[str, ...]
    enabled: bool
    file_name: str | None
    mod_type: ModType = ModType.REGULAR
    factorio_version: str | None = None


@dataclass(frozen=True, slots=True)
class ModState:
    """Immutable input to a lookup. Read once per catalogue review, including bulk checks."""

    game_version: str
    mods: Mapping[str, Installed]
    can_replace_coremods: bool

    @staticmethod
    def portal_id(mod: Mod_Factorio) -> str:
        if mod.metadata.name:
            return mod.metadata.name
        for page in mod.cfg.mod_pages:
            if known_mod_page_provider_for_url(page.url) is KnownModPageProvider.FACTORIO_MODS:
                return factorio_link_id(page.url)
        return mod.factorio_mod_id

    @property
    def series(self) -> str:
        return ".".join(self.game_version.split(".")[:2])

    def compatible(self, series: str) -> bool:
        return self.series == series or (self.series == "1.0" and series == "0.18")

    @classmethod
    def read(cls, app: App, *, can_replace_coremods: bool) -> Self:
        game = app.detect_installed_version() or app.cfg.version
        if not game or not game.main or not re.fullmatch(FACTORIO_MOD_VERSION, game.main):
            raise ValueError("Cannot determine the installed Factorio version.")
        manager = app.has_mod_manager
        enabled = FactorioModList.load(manager.folder / FACTORIO_MOD_LIST)
        mods: dict[str, Installed] = {}
        data = app.directory / "data"
        if data.exists() and not data.is_dir():
            raise ValueError("Invalid Factorio data directory.")
        for path in sorted(data.glob("*/info.json")):
            info = _factorio_mod_metadata_from_archive(path.parent)
            if info is None:
                raise ValueError("Factorio data changed during discovery. Refresh the catalogue.")
            name = info.name or path.parent.name
            if name in mods or not re.fullmatch(FACTORIO_MOD_ID, name):
                raise ValueError("Invalid or duplicate built-in Factorio mod ID.")
            mods[name] = Installed(
                title=info.title or name, version=info.version, dependencies=info.dependencies,
                enabled=enabled.state_for(name) is not False, file_name=None,
            )
        mods.setdefault("base", Installed("Base", game.main, (), True, None))
        for mod in manager.index.values():
            if not isinstance(mod, Mod_Factorio):
                raise ValueError("Invalid Factorio mod manager.")
            name = cls.portal_id(mod)
            if name in mods:
                raise ValueError(f"Multiple installations of {name}. Remove the duplicate before continuing.")
            mods[name] = Installed(
                title=mod.friendly, version=mod.detect_version(), dependencies=mod.metadata.dependencies,
                enabled=mod.cfg.placement is ModPlacement.SERVER_ENABLED, file_name=mod.name,
                mod_type=mod.mod_type, factorio_version=mod.metadata.factorio_version,
            )
        return cls(game.main, mods, can_replace_coremods)


@dataclass(frozen=True, slots=True)
class Resolution:
    plan: FactorioModPlan
    downloads: Mapping[str, Release]


def _dependency(parent: str, raw: str) -> FactorioDependency | None:
    match = _DEPENDENCY.fullmatch(raw.strip())
    if not match:
        raise ValueError(f"{parent} has an invalid dependency {raw!r}.")
    name, prefix = match["id"], match["prefix"]
    if prefix == "!":
        # Factorio ignores version constraints on incompatible mods.
        requirement = FactorioRequirement(parent=parent, kind="incompatible")
    else:
        optional = prefix in ("?", "(?)", "+")
        if (optional or name == "base") and not match["version"]:
            return None
        requirement = FactorioRequirement(
            parent=parent,
            kind="optional" if optional else "required",
            operator=VersionOperator(match["operator"]) if match["operator"] else None,
            version=match["version"],
        )
    return FactorioDependency(mod_id=name, requirement=requirement)


def _dependencies(parent: str, declarations: tuple[str, ...]) -> tuple[FactorioDependency, ...]:
    return tuple(dict.fromkeys(dep for raw in declarations if (dep := _dependency(parent, raw)) is not None))


def _conflict(dependency: FactorioDependency, target: Installed | Release | None) -> str | None:
    """Check an edge against one version, independent of the direction of the lookup."""
    name, req = dependency.mod_id, dependency.requirement
    if target is None or (isinstance(target, Installed) and not target.enabled):
        return f"{req.parent} requires {name}." if req.kind == "required" else None
    if req.kind == "incompatible":
        return f"{req.parent} cannot run with {name}."
    if req.operator and (
        not target.version or not re.fullmatch(FACTORIO_MOD_VERSION, target.version)
        or not _matches(target.version, (req,))
    ):
        condition = " when enabled" if req.kind == "optional" else ""
        return f"{req.parent} requires {name} {req.operator} {req.version}{condition}."
    return None


@dataclass(frozen=True, slots=True)
class _Choice:
    change: FactorioModChange
    dependencies: tuple[FactorioDependency, ...]
    release: Release | None = None


def _requirements(
    root: str, choices: Mapping[str, _Choice],
) -> tuple[dict[str, tuple[FactorioRequirement, ...]], list[FactorioDependency]]:
    """Follow only edges reachable from the root, even when an obsolete branch has cycles."""
    parents: dict[str, list[FactorioRequirement]] = {root: []}
    conditional: list[FactorioDependency] = []
    pending = deque([root])
    while pending:
        choice = choices.get(pending.popleft())
        if choice is None:
            continue
        for dependency in choice.dependencies:
            name, req = dependency.mod_id, dependency.requirement
            if req.kind != "required":
                conditional.append(dependency)
                continue
            if name not in parents:
                pending.append(name)
                parents[name] = []
            parents[name].append(req)
    # A mod required by one parent must also satisfy its other parents' optional constraints.
    for dependency in conditional:
        if dependency.requirement.kind == "optional" and dependency.mod_id in parents:
            parents[dependency.mod_id].append(dependency.requirement)
    return {name: tuple(group) for name, group in parents.items()}, conditional


class ModPortal:
    """Share one HTTP client and one metadata lookup per project within a request."""

    def __init__(self, state: ModState, muxer: Muxer) -> None:
        self.state = state
        self._muxer = muxer
        self._projects: dict[str, asyncio.Task[_Project]] = {}

    @classmethod
    @asynccontextmanager
    async def open(cls, state: ModState) -> AsyncGenerator[Self]:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as http, Muxer(http=http) as muxer:
            yield cls(state, muxer)

    async def _project(self, name: str) -> _Project:
        # Share in-flight requests and failures as well as successful responses.
        if name not in self._projects:
            self._projects[name] = asyncio.create_task(self._fetch_project(name))
        return await self._projects[name]

    async def _fetch_project(self, name: str) -> _Project:
        if not re.fullmatch(FACTORIO_MOD_ID, name):
            raise ValueError("Invalid Factorio mod ID.")
        try:
            mod = await self._muxer.get_mod(Provider.WUBE, ModID(provider=Provider.WUBE, id=name), author_resolution=False)
            project = _Project.model_validate(mod.raw)
        except NotFound:
            project = _Project(name=name, releases=())
        except (ModMuxError, httpx.HTTPError, TimeoutError, ValidationError) as error:
            raise PortalError(f"Cannot read Mod Portal data for {name}.") from error
        if project.name != name:
            raise PortalError(f"The Mod Portal returned a different mod for {name}.")
        compatible = tuple(sorted(
            (release for release in project.releases if self.state.compatible(release.info_json.factorio_version)),
            key=lambda release: (_version(release.version), release.released_at or ""), reverse=True,
        ))
        return project.model_copy(update={"releases": compatible})

    async def versions(self, name: str) -> FactorioModVersions:
        project = await self._project(name)
        return FactorioModVersions(
            mod_id=name, game_version=self.state.game_version, versions=tuple(r.option() for r in project.releases),
        )

    @cached_property
    def _dependents(self) -> dict[str, list[FactorioDependency]]:
        """Index enabled mods once for all update checks in a batch."""
        index: dict[str, list[FactorioDependency]] = {}
        for parent, mod in self.state.mods.items():
            if not mod.enabled:
                continue
            for raw in dict.fromkeys(mod.dependencies):
                try:
                    dependency = _dependency(parent, raw)
                except ValueError:
                    # An invalid local declaration must not prevent repair of an unrelated mod.
                    log.warning("Cannot check dependency %r in %s", raw, parent)
                    continue
                if dependency is not None:
                    index.setdefault(dependency.mod_id, []).append(dependency)
        return index

    def _new_conflicts(
        self, choices: Mapping[str, _Choice], downloads: Mapping[str, Release],
    ) -> dict[FactorioDependency, str]:
        """Only warn if this change breaks a previously valid requirement outside the plan."""
        conflicts: dict[FactorioDependency, str] = {}
        for name, release in downloads.items():
            for dependency in self._dependents.get(name, ()):
                parent = choices.get(dependency.requirement.parent)
                if parent and parent.change.action is not Action.SKIP:
                    continue
                if reason := _conflict(dependency, release):
                    if not _conflict(dependency, self.state.mods.get(name)):
                        conflicts[dependency] = reason
        return conflicts

    async def _choose(
        self, name: str, requirements: tuple[FactorioRequirement, ...], *,
        root: bool, version: str | None, skip: bool,
    ) -> _Choice:
        local = self.state.mods.get(name)
        current = local.version if local else None
        title = local.title if local else name
        vanilla = local is not None and local.file_name is None

        def choice(action: Action, reason: str | None = None, release: Release | None = None) -> _Choice:
            target = local if action is Action.KEEP else release
            change = FactorioModChange(
                mod_id=name, title=title, page_url=None if vanilla else factorio_mod_url(name), action=action,
                installed_version=current, target_version=target.version if target else None,
                file_name=target.file_name if target else None, required_by=requirements, reason=reason,
            )
            metadata = target.info_json if isinstance(target, Release) else target
            try:
                dependencies = _dependencies(name, metadata.dependencies) if metadata else ()
            except ValueError:
                reason = f"Cannot read the dependency list for {name}."
                return _Choice(change.model_copy(update={"action": Action.BLOCKED, "reason": reason}), ())
            return _Choice(change, dependencies, release)

        if skip:
            return choice(Action.SKIP, f"Required dependency {name} will not be installed or changed.")
        can_keep = False
        if local:
            if not local.enabled:
                return choice(Action.BLOCKED, f"{name} is disabled.")
            if not current or not re.fullmatch(FACTORIO_MOD_VERSION, current):
                return choice(Action.BLOCKED, f"Cannot determine the installed version of {name}.")
            can_keep = _matches(current, requirements) and (
                local.factorio_version is None or self.state.compatible(local.factorio_version)
            )
            if not root and can_keep:
                return choice(Action.KEEP)
            if vanilla:
                return choice(Action.BLOCKED, f"Cannot change {name} separately from Factorio.")
        try:
            project = await self._project(name)
        except PortalError as error:
            if root:
                raise
            return choice(Action.BLOCKED, str(error))
        title = project.title or title
        release = next((
            item for item in project.releases
            if (version is None or item.version == version) and _matches(item.version, requirements)
        ), None)
        if not release:
            if version:
                return choice(Action.BLOCKED, f"{name} {version} is unavailable or incompatible.")
            return choice(Action.BLOCKED, f"No release of {name} meets the requirements for Factorio {self.state.series}.")
        if current is None:
            return choice(Action.INSTALL, release=release)
        target_version = _version(release.version)
        installed_version = _version(current)
        if target_version == installed_version:
            if local and local.factorio_version and not self.state.compatible(local.factorio_version):
                return choice(Action.BLOCKED, f"The installed release of {name} requires Factorio {local.factorio_version}.")
            return choice(Action.KEEP)
        if target_version < installed_version and version is None:
            if root and can_keep:
                return choice(Action.KEEP, "The installed version is newer than the latest compatible release.")
            return choice(Action.BLOCKED, f"Select an older version of {name} separately to downgrade it.")
        if local and local.mod_type.classification_locked:
            return choice(Action.BLOCKED, f"{name} is managed by the server.")
        if local and local.mod_type is ModType.COREMOD and not self.state.can_replace_coremods:
            return choice(Action.BLOCKED, f"Sudo access is required to replace coremod {name}.")
        return choice(Action.DOWNGRADE if target_version < installed_version else Action.UPDATE, release=release)

    async def resolve(
        self, root: str, version: str | None = None, skip: tuple[str, ...] = (),
    ) -> Resolution:
        """Rebuild edges after a shared requirement changes a release, dropping obsolete branches."""
        if root in skip:
            raise ValueError("Cannot skip the requested mod.")
        skipped = frozenset(skip)
        choices = {root: await self._choose(root, (), root=True, version=version, skip=False)}
        seen: set[tuple[FactorioModChange, ...]] = set()
        cycle: str | None = None
        while True:
            graph, conflicts = _requirements(root, choices)
            changed = [
                name for name, req in graph.items()
                if name in choices and choices[name].change.required_by != req
            ]
            if not changed and graph.keys() == choices.keys():
                break
            if changed:
                # Resolve changed parents before requesting metadata for potentially obsolete children.
                state = tuple(item.change for item in choices.values())
                if state in seen:
                    # Keep the conflicting requirements visible so the operator can review each dependency.
                    cycle = f"Conflicting version requirements for {', '.join(changed)}. Review the dependencies."
                    break
                seen.add(state)
            choices = {name: choices[name] for name in graph if name in choices}
            for name in changed or [key for key in graph if key not in choices]:
                choices[name] = await self._choose(
                    name, graph[name], root=name == root, version=version if name == root else None, skip=name in skipped,
                )
        if skipped - choices.keys():
            raise ValueError("Only required dependencies in this preview can be skipped.")
        if cycle:
            changes = tuple(
                choices[name].change.model_copy(update={"required_by": requirements})
                for name, requirements in graph.items() if name in choices
            )
        else:
            changes = tuple(item.change for item in choices.values())
        downloads = {} if cycle else {name: item.release for name, item in choices.items() if item.release}
        blocked = cycle or next((change.reason for change in changes if change.action is Action.BLOCKED), None)
        if not blocked:
            for dependency in conflicts:
                target = downloads.get(dependency.mod_id) or self.state.mods.get(dependency.mod_id)
                if blocked := _conflict(dependency, target):
                    break
        introduced = self._new_conflicts(choices, downloads)
        warnings: list[str] = []
        if skipped:
            warnings.append(f"You chose to skip required dependencies ({', '.join(sorted(skipped))}).")
        warnings.extend(introduced.values())
        if warnings:
            warnings.append("Factorio may fail to start.")
        plan = FactorioModPlan(
            game_version=self.state.game_version, root=changes[0], dependencies=changes[1:],
            conflicts=tuple(introduced), blocked=blocked, warning=" ".join(warnings) or None,
        )
        return Resolution(plan, {} if blocked else downloads)


def _verify_archive(path: Path, name: str, release: Release) -> None:
    metadata = _factorio_mod_metadata_from_archive(path)
    if (
        metadata is None or metadata.name != name or metadata.version != release.version
        or (metadata.factorio_version or _DEFAULT_SERIES) != release.info_json.factorio_version
        or set(_dependencies(name, metadata.dependencies)) != set(_dependencies(name, release.info_json.dependencies))
    ):
        raise PortalError(f"The downloaded archive does not match {name} {release.version}.")


async def _save_archive(response: aiohttp.ClientResponse, path: Path, remaining: int, checksum: str) -> int:
    """Limit actual bytes across the entire plan, even if the server omits Content-Length."""
    expected = response.content_length or 0
    if expected > remaining:
        raise PortalError(_DOWNLOAD_LIMIT_ERROR)
    await run_blocking_owned(require_free_disk_space, path.parent, expected)
    next_check = SPACE_CHECK_INTERVAL_BYTES
    received = 0
    digest = hashlib.sha1()
    with path.open("xb") as output:
        async for chunk in response.content.iter_chunked(_DOWNLOAD_CHUNK):
            received += len(chunk)
            if received > remaining:
                raise PortalError(_DOWNLOAD_LIMIT_ERROR)
            if received >= next_check:
                await run_blocking_owned(require_free_disk_space, path.parent, len(chunk))
                next_check = received + SPACE_CHECK_INTERVAL_BYTES
            digest.update(chunk)
            await run_blocking_owned(output.write, chunk)
    if digest.hexdigest() != checksum.lower():
        raise PortalError(f"Checksum mismatch for {path.name}.")
    return received


async def download(directory: Path, settings_dir: Path, releases: Mapping[str, Release]) -> None:
    """Download only pinned releases. Never expose a URL that contains a token."""
    try:
        credentials = await run_blocking_owned(read_factorio_install_credentials, factorio_server_settings_path(settings_dir))
    except (OSError, ValueError):
        raise ValueError("Cannot read Factorio server credentials.") from None
    token = next((item for item in credentials if item.kind is AppInstallInput.FACTORIO_TOKEN), None)
    if token is None:
        raise ValueError("Set the Factorio username and token in server-settings.json.")
    params = {"username": token.username, "token": token.secret}
    if len({release.file_name.casefold() for release in releases.values()}) != len(releases):
        raise PortalError("Multiple releases use the same archive name.")
    remaining = config.NODE_API_MOD_UPLOAD_MAX_BYTES
    timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=300)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for name, release in releases.items():
            path = directory / release.file_name
            try:
                async with session.get(_PORTAL + release.download_url, params=params, allow_redirects=True) as response:
                    if response.status != 200:
                        raise PortalError(f"Download failed for {name} (HTTP {response.status}).")
                    remaining -= await _save_archive(response, path, remaining, release.sha1)
            except (aiohttp.ClientError, TimeoutError):
                raise PortalError(f"Download failed for {name}.") from None
            try:
                await run_blocking_owned(_verify_archive, path, name, release)
            except ValueError:
                raise PortalError(f"Invalid mod archive for {name}.") from None
