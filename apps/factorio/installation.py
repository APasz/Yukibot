"""Fresh Factorio provisioning with isolated, disposable world verification."""

import json
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

import config
from _async_utils import run_blocking_cancellable
from _file import atomic_write_bytes
from apps._config import AppVersion, FactorioUpdateBranch
from apps._install_types import AppInstallInput, FACTORIO_CREDENTIAL_KINDS, FactorioCredentialKind
from apps.factorio import (
    ensure_factorio_config_files,
    factorio_config_path,
)
from apps.factorio.releases import (
    _ensure_factorio_binary_executable,
    _factorio_platform_build,
    _load_json_object,
    require_factorio_release,
    download_factorio_release,
    extract_factorio_release,
    factorio_version_text,
    fetch_factorio_releases,
    run_factorio_command,
)

_VERIFICATION_TIMEOUT_SECONDS = 120
_VERIFICATION_WORLD_SIZE = 64


@dataclass(frozen=True, slots=True)
class FactorioInstallCredentials:
    username: str
    kind: FactorioCredentialKind
    secret: str = field(repr=False)

    def __post_init__(self) -> None:
        if self.kind not in FACTORIO_CREDENTIAL_KINDS:
            raise ValueError("Factorio authentication must use a token or account password.")
        if not self.username.strip() or not self.secret:
            raise ValueError("Factorio authentication requires a username and credential.")

    def to_inputs(self) -> dict[AppInstallInput, str]:
        return {AppInstallInput.FACTORIO_USERNAME: self.username, self.kind: self.secret}


def read_factorio_install_credentials(settings_path: Path) -> tuple[FactorioInstallCredentials, ...]:
    """Read available credentials, preferring tokens and preserving passwords exactly."""
    settings = _load_json_object(settings_path.read_text(config.STR_ENCODE), label="Factorio server settings")
    values: dict[AppInstallInput, str] = {}
    for key in (AppInstallInput.FACTORIO_USERNAME, AppInstallInput.FACTORIO_TOKEN, AppInstallInput.FACTORIO_PASSWORD):
        value = settings.get(key.removeprefix("factorio_"), "")
        if not isinstance(value, str):
            raise ValueError("Saved Factorio authentication fields must be text.")
        values[key] = key.normalise(value)
    username = values[AppInstallInput.FACTORIO_USERNAME]
    if not username:
        return ()
    return tuple(
        FactorioInstallCredentials(username, kind, values[kind])
        for kind in FACTORIO_CREDENTIAL_KINDS
        if values[kind]
    )


def factorio_install_credentials(
    *,
    public_listing: bool,
    inputs: Mapping[AppInstallInput, str],
) -> FactorioInstallCredentials | None:
    """Validate the conditional username and exactly one public-listing credential."""
    if not public_listing:
        if inputs:
            raise ValueError("Factorio credentials require public listing to be enabled.")
        return None
    username = inputs.get(AppInstallInput.FACTORIO_USERNAME, "").strip()
    if not username:
        raise ValueError("Factorio username is required for public listing.")
    secrets: tuple[tuple[FactorioCredentialKind, str], ...] = tuple(
        (kind, secret)
        for kind in FACTORIO_CREDENTIAL_KINDS
        if (secret := kind.normalise(inputs.get(kind, "")))
    )
    if len(secrets) != 1:
        raise ValueError("Public listing requires exactly one Factorio token or account password.")
    kind, secret = secrets[0]
    return FactorioInstallCredentials(username, kind, secret)


async def verify_factorio_installation(directory: Path) -> None:
    """Generate and simulate a tiny world without touching production saves or mods."""
    directory = directory.absolute()
    binary = directory / _factorio_platform_build().binary_path
    _ensure_factorio_binary_executable(binary)
    with tempfile.TemporaryDirectory(prefix=".install-verification-", dir=directory) as temporary:
        scratch = Path(temporary)
        settings = scratch / "config.ini"
        settings.write_text(
            f"[path]\nread-data={directory / 'data'}\nwrite-data={scratch}\n",
            encoding=config.STR_ENCODE,
        )
        map_settings = scratch / "map-gen-settings.json"
        map_settings.write_text(
            json.dumps({"width": _VERIFICATION_WORLD_SIZE, "height": _VERIFICATION_WORLD_SIZE}),
            encoding=config.STR_ENCODE,
        )
        world = scratch / "verification.zip"
        command = [
            str(binary),
            "--config",
            str(settings),
            "--mod-directory",
            str(scratch / "mods"),
        ]
        await run_factorio_command(
            [*command, "--create", str(world), "--map-gen-settings", str(map_settings)],
            directory=scratch,
            timeout=_VERIFICATION_TIMEOUT_SECONDS,
            failure_label="Factorio installation verification failed",
        )
        if not world.is_file():
            raise RuntimeError("Factorio verification did not produce its temporary world.")
        await run_factorio_command(
            [
                *command,
                "--benchmark",
                str(world),
                "--benchmark-ticks",
                "1",
                "--benchmark-runs",
                "1",
            ],
            directory=scratch,
            timeout=_VERIFICATION_TIMEOUT_SECONDS,
            failure_label="Factorio installation verification failed",
        )


def _extract_installation(directory: Path, archive: Path, cancelled: Event) -> None:
    with tempfile.TemporaryDirectory(prefix=".install-extraction-", dir=directory) as temporary:
        root = extract_factorio_release(archive, Path(temporary), cancelled)
        _ensure_factorio_binary_executable(root / _factorio_platform_build().binary_path)
        for child in root.iterdir():
            if cancelled.is_set():
                raise InterruptedError("Factorio installation cancelled.")
            child.replace(directory / child.name)


def _prepare_server_settings(
    directory: Path,
    *,
    friendly_name: str,
    credentials: FactorioInstallCredentials | None,
) -> None:
    ensure_factorio_config_files(directory)
    pointer = factorio_config_path(directory, "server-settings.json")
    payload = _load_json_object(pointer.read_text(config.STR_ENCODE), label="Factorio server settings")
    payload.update(
        name=friendly_name,
        visibility={"public": credentials is not None, "lan": False},
        username=credentials.username if credentials is not None else "",
        token=credentials.secret
        if credentials is not None and credentials.kind is AppInstallInput.FACTORIO_TOKEN
        else "",
        password=credentials.secret
        if credentials is not None and credentials.kind is AppInstallInput.FACTORIO_PASSWORD
        else "",
    )
    pointer.chmod(0o600)
    atomic_write_bytes(pointer, json.dumps(payload, indent=4).encode(config.STR_ENCODE))
    for name in ("saves", "mods"):
        (directory / name).mkdir(exist_ok=True)


async def prepare_factorio_install(
    directory: Path,
    *,
    branch: FactorioUpdateBranch,
    friendly_name: str,
    credentials: FactorioInstallCredentials | None,
    report: Callable[[str], None],
) -> AppVersion:
    versions = await fetch_factorio_releases()
    if branch not in versions:
        raise ValueError(f"Factorio {branch.display_label} has no available headless release.")
    version_text = factorio_version_text(versions[branch])
    report(f"Downloading Factorio {version_text} ({branch.display_label}).")
    archive = directory / ".factorio-download.tar.xz"
    last_reported_percent = -1

    def progress(downloaded: int, total: int | None) -> None:
        nonlocal last_reported_percent
        if total is not None and total > 0:
            percent = min(100, downloaded * 100 // total)
            if percent != last_reported_percent:
                last_reported_percent = percent
                report(f"Downloading Factorio: {percent}%.")

    try:
        await download_factorio_release(archive, version_text=version_text, progress=progress)
        report("Extracting Factorio.")
        cancelled = Event()
        await run_blocking_cancellable(cancelled, _extract_installation, directory, archive, cancelled)
    finally:
        archive.unlink(missing_ok=True)
    version = require_factorio_release(directory, version_text)
    report("Verifying Factorio with a disposable world.")
    await verify_factorio_installation(directory)
    _prepare_server_settings(directory, friendly_name=friendly_name, credentials=credentials)
    report("Factorio verified. The real world will be generated on first start.")
    return version
