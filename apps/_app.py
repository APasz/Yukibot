from __future__ import annotations

import asyncio
import contextlib
import enum
import logging
import os
import subprocess
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, Awaitable, Collection, Coroutine, Generator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from pathlib import Path
from threading import Lock
from typing import IO, BinaryIO, Callable, ClassVar, Final, Generic, TypeVar, cast

import hikari
import psutil
from hikari.snowflakes import Snowflake

import _errors
import config
from _async_utils import run_blocking, run_blocking_owned
from _discord import AM_Receiver as AM_Receiver
from _file import FileStamp, read_log_tail
from _file import LogTail as AppStdoutTail
from _security import Power_Level
from apps._blueprint_files import AppBlueprintEntry
from apps._client_pack_changelog import client_pack_changelog
from apps._config import (
    App_Config,
    AppInstallProfile,
    AppModCapabilities,
    AppVersion,
    ClientPackModSnapshot,
    ClientPackNameChange,
    ClientPackRelease,
    Mod_Config,
    RelayChannelSource,
    mod_capabilities_for_scope,
    next_client_pack_version,
    normalise_app_version,
    normalise_client_pack_mod_snapshots,
)
from apps._config_files import AppConfigFileRoot, ConfigFiles
from apps._config_models import ConfigDocument
from apps._console import ConsoleAction, ConsoleResponseSource
from apps._logs import CAPTURES, LOG_PREVIEW_BYTES, LogPattern, maintain_captures, rotate_captures
from apps._map_models import MapProvider
from apps._mod import Mod, Mod_Manager
from apps._mod_catalog import LocalModSource, ModCatalog, ModInventorySource
from apps._names import NameGroup
from apps._platform import LINUX_X86_64, AppPlatform
from apps._process import signal_app_process as signal_app_process
from apps._save_files import AppSaveEntry, AppSaveRoot, list_app_save_files
from apps._save_models import SaveFormat, SavePolicy
from apps._save_storage import PreparedSave
from apps._save_transactions import (
    RECOVERY_REQUIRED,
    SaveRecoveryError,
    delete_save,
    pending_import,
    recover_save_import,
)
from apps._settings import App_Settings, Settings_Manager, reference_ids
from apps._steam import SteamGameServerLoginTokenStatus, normalise_steam_game_server_login_token
from apps._update_models import AppUpdateInfo, AppUpdateStatus, UpdateProgress
from apps._updater import SteamCmd_Update_Manager, Update_Manager, UpdateGuard
from config import Activity_Manager
from identity import Name_Cache
from relay_notices import PlayerSessionAction, PlayerSessionNotice, RelayNoticeSource, render_pack_text

log = logging.getLogger(__name__)

ConfigT = TypeVar("ConfigT", bound=App_Config, default=App_Config, covariant=True)
AppProviderT = TypeVar("AppProviderT", bound="App", default="App", covariant=True)


def _nonblank_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be text.")
    if not (text := value.strip()):
        raise ValueError(f"{field} must not be blank.")
    return text


def _validate_platforms(platforms: Collection[object], adapter: str) -> None:
    if not isinstance(platforms, frozenset) or any(not isinstance(target, AppPlatform) for target in platforms):
        raise TypeError(f"{adapter}.supported_platforms must be a frozenset of AppPlatform values.")
    if not platforms:
        raise ValueError(f"{adapter}.supported_platforms must not be empty.")


class ChatRelaySupport(enum.StrEnum):
    NONE = "none"
    INBOUND = "inbound"
    OUTBOUND = "outbound"
    BIDIRECTIONAL = "bidirectional"

    @property
    def capability_label(self) -> str | None:
        if self is ChatRelaySupport.NONE:
            return None
        if self is ChatRelaySupport.INBOUND:
            return "Chat -> Game"
        if self is ChatRelaySupport.OUTBOUND:
            return "Game -> Chat"
        return "Game <-> Chat"

    @property
    def display_value(self) -> str:
        if self is ChatRelaySupport.NONE:
            return "Unsupported"
        if self is ChatRelaySupport.INBOUND:
            return "Chat -> Game"
        if self is ChatRelaySupport.OUTBOUND:
            return "Game -> Chat"
        return "Game <-> Chat"

    @property
    def supports_inbound(self) -> bool:
        return self in {ChatRelaySupport.INBOUND, ChatRelaySupport.BIDIRECTIONAL}

    @property
    def supports_outbound(self) -> bool:
        return self in {ChatRelaySupport.OUTBOUND, ChatRelaySupport.BIDIRECTIONAL}


class AppVersionSource(enum.StrEnum):
    STARTUP = "startup"
    INSTALLED_FILES = "installed_files"
    INSTANCE_CONFIG = "instance_config"


class NetworkProtocol(enum.StrEnum):
    """A transport protocol used by an app listener."""

    TCP = "tcp"
    UDP = "udp"


@dataclass(frozen=True, slots=True)
class AppPortClaim:
    """One host-wide network port reserved by a running app."""

    protocol: NetworkProtocol
    port: int
    purpose: str

    def __post_init__(self) -> None:
        _errors.require_type(self.protocol, NetworkProtocol, "App port claim protocol must be a NetworkProtocol.")
        if type(self.port) is not int:
            raise TypeError("App port claim port must be an integer.")
        if not 1 <= self.port <= 65535:
            raise ValueError("App port claim port must be between 1 and 65535.")
        object.__setattr__(self, "purpose", _nonblank_text(self.purpose, "App port claim purpose"))

    @property
    def endpoint(self) -> tuple[NetworkProtocol, int]:
        return (self.protocol, self.port)

    @property
    def display_name(self) -> str:
        return f"{self.protocol.value.upper()} port {self.port}"


def tcp_udp_port_claims(*, port: int, purpose: str) -> tuple[AppPortClaim, AppPortClaim]:
    """Build paired TCP and UDP claims for one listener port."""

    return (
        AppPortClaim(protocol=NetworkProtocol.TCP, port=port, purpose=purpose),
        AppPortClaim(protocol=NetworkProtocol.UDP, port=port, purpose=purpose),
    )


@dataclass(frozen=True, slots=True)
class RelayAdvancementTerms:
    singular: str = "Advancement"
    plural: str = "Advancements"

    def __post_init__(self) -> None:
        if not self.singular.strip():
            raise ValueError("Relay advancement singular term must not be empty.")
        if not self.plural.strip():
            raise ValueError("Relay advancement plural term must not be empty.")


class AppRuntimeFaultKind(enum.StrEnum):
    CRASH = "crash"
    UNEXPECTED_EXIT = "unexpected_exit"


class AppRuntimeFaultCode(enum.StrEnum):
    """Stable identifiers for recognised, user-actionable app runtime faults."""

    GMOD_STEAM_GAME_SERVER_LOGIN_TOKEN_REJECTED = "gmod_steam_game_server_login_token_rejected"
    STEAM_GAME_SERVER_LOGIN_TOKEN_EXPIRED = "steam_game_server_login_token_expired"


@dataclass(frozen=True, slots=True)
class AppRuntimeFault:
    kind: AppRuntimeFaultKind
    summary: str | None = None
    code: AppRuntimeFaultCode | None = None
    remediation: str | None = None

    def __post_init__(self) -> None:
        _errors.require_type(self.kind, AppRuntimeFaultKind, "App runtime fault kind must be an AppRuntimeFaultKind.")
        if self.code is not None:
            _errors.require_type(self.code, AppRuntimeFaultCode, "App runtime fault code must be an AppRuntimeFaultCode.")
        if self.summary is not None:
            object.__setattr__(self, "summary", _nonblank_text(self.summary, "App runtime fault summary"))
        if self.remediation is not None:
            object.__setattr__(self, "remediation", _nonblank_text(self.remediation, "App runtime fault remediation"))
        if self.code is not None and self.summary is None:
            raise ValueError("A recognised app runtime fault must include a summary.")

    @property
    def status_label(self) -> str:
        """Return the concise user-facing state represented by this fault."""

        if self.kind is AppRuntimeFaultKind.CRASH:
            return "Crashed"
        return "Stopped unexpectedly"

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "AppRuntimeFault":
        raw_kind: object | None = payload.get("kind")
        raw_summary: object | None = payload.get("summary")
        raw_code: object | None = payload.get("code")
        raw_remediation: object | None = payload.get("remediation")
        if not isinstance(raw_kind, str):
            raise ValueError("App runtime fault kind is invalid.")
        if raw_summary is not None and not isinstance(raw_summary, str):
            raise ValueError("App runtime fault summary is invalid.")
        if raw_code is not None and not isinstance(raw_code, str):
            raise ValueError("App runtime fault code is invalid.")
        if raw_remediation is not None and not isinstance(raw_remediation, str):
            raise ValueError("App runtime fault remediation is invalid.")
        try:
            kind: AppRuntimeFaultKind = AppRuntimeFaultKind(raw_kind)
        except ValueError as xcp:
            raise ValueError("App runtime fault kind is invalid.") from xcp
        try:
            code = AppRuntimeFaultCode(raw_code) if raw_code is not None else None
        except ValueError as xcp:
            raise ValueError("App runtime fault code is invalid.") from xcp
        return cls(kind=kind, summary=raw_summary, code=code, remediation=raw_remediation)

    def to_mapping(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "summary": self.summary,
            "code": None if self.code is None else self.code.value,
            "remediation": self.remediation,
        }


@dataclass(frozen=True, slots=True)
class AppActivityProviderMetadata:
    provider_id: str
    label: str

    def __post_init__(self) -> None:
        if not self.provider_id.strip():
            raise ValueError("App activity provider id must not be empty.")
        if not self.label.strip():
            raise ValueError("App activity provider label must not be empty.")


class AppActivityProvider(ABC, Generic[AppProviderT]):
    metadata: ClassVar[AppActivityProviderMetadata]
    silent: bool = config.SILENT_DEBUG
    prio: int = 50
    activity_field: config.DiscordActivityField | None = None
    activity_scope_name: str | None = None
    task_funcs: tuple[Callable[[], Coroutine[object, object, None]], ...]

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if cls is AppActivityProvider:
            return
        metadata = getattr(cls, "metadata", None)
        if not isinstance(metadata, AppActivityProviderMetadata):
            raise TypeError(f"{cls.__name__} must define AppActivityProviderMetadata in metadata.")

    def __init__(self, app: AppProviderT) -> None:
        self.app: Final[AppProviderT] = app
        self.activity_scope_name = app.name
        try:
            self.task_funcs = tuple(self.task_funcs)
        except AttributeError:
            self.task_funcs = ()

    @property
    def provider_id(self) -> str:
        return self.metadata.provider_id

    @property
    def label(self) -> str:
        return self.metadata.label

    @abstractmethod
    async def get(self) -> str | None:
        raise NotImplementedError

    async def detail(self) -> str | None:
        return None


@dataclass(frozen=True, slots=True)
class AppActivityProviderEntry:
    provider_id: str
    label: str
    enabled: bool
    current_value: str | None = None
    detail_value: str | None = None

    def __post_init__(self) -> None:
        if not self.provider_id.strip():
            raise ValueError("App activity provider id must not be empty.")
        if not self.label.strip():
            raise ValueError("App activity provider label must not be empty.")
        if self.current_value is not None and not self.current_value.strip():
            raise ValueError("App activity provider current value must not be blank.")
        if self.detail_value is not None and not self.detail_value.strip():
            raise ValueError("App activity provider detail value must not be blank.")


class App(Generic[ConfigT], ABC):
    game_log_patterns: ClassVar[tuple[LogPattern, ...]] = ()
    _log_maintenance: asyncio.Task[None] | None = None
    _log_maintenance_requested = False
    active_game_log: Path | None = None
    supported_platforms: ClassVar[frozenset[AppPlatform]] = frozenset({LINUX_X86_64})
    cfg_cls: type[ConfigT] = cast(type[ConfigT], App_Config)
    bot: hikari.GatewayBot
    cfg: Final[ConfigT]
    file_instances: Path
    name: str
    friendly: str
    scope: str
    name_platforms: tuple[str, ...] = ()
    preferred_name_platform: str | None = None
    proc_name: str
    proc_cmd: list[str]
    directory: Path
    dir_log: Path
    server_log: Path | None
    mods: Mod_Manager | None = None
    mod_catalog: ModCatalog | None = None
    settings: Settings_Manager | None = None
    updater: Update_Manager | None = None
    process: subprocess.Popen[str] | None = None
    file_stdout: Path
    file_errout: Path
    _stdout_tail_cache: tuple[tuple[FileStamp, int, int], AppStdoutTail] | None = None
    act_err_counts: dict[str, int] = {}
    act_err_threshold: int = 25
    am_receiver: "AM_Receiver | None" = None
    chat_relay_outbound: bool = False
    cmd_start: list[str]
    cmd_cwd: Path | None = None
    shell: bool = False
    pipe_stdout: bool = True
    uses_process_group_termination: bool = False
    match_leftover_cwd: bool = False
    graceful_stop_timeout_seconds: float = 30.0
    _stderr_task = None
    _running: bool = False
    chat_channel: hikari.Snowflake | None = None
    chat_channels: tuple[hikari.Snowflake, ...] = ()
    chat_channel_override: hikari.Snowflake | None = None
    chat_channel_overrides: tuple[hikari.Snowflake, ...] = ()
    chat_channel_source: RelayChannelSource = RelayChannelSource.NONE
    activity_manager: Activity_Manager
    providers: list[AppActivityProvider]
    manage_embed_color: int = 0x96212B
    relay_advancement_terms: RelayAdvancementTerms = RelayAdvancementTerms()
    relay_notice_player_session_supported: bool = False
    relay_notice_player_death_supported: bool = False
    relay_notice_progress_supported: bool = False
    rcon_requires_online_players_default: bool = False
    _instance_config_change_handler: Callable[["App"], None] | None = None
    _name_changes_pending_persistence: bool = False
    lifecycle_started_at: datetime | None = None
    runtime_fault: AppRuntimeFault | None = None
    _unexpected_stop_exit_code: int | None = None
    config_file_read_level_override: Power_Level | None = None
    config_file_write_level_override: Power_Level | None = None
    save_file_write_level_override: Power_Level | None = None

    @cached_property
    def name_cache(self) -> Name_Cache:
        return Name_Cache()

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        _validate_platforms(cls.supported_platforms, cls.__name__)

    @classmethod
    def platform_support_error(cls, host: AppPlatform | None = None) -> str | None:
        """Explain why this adapter is unavailable on the current host."""
        try:
            current = AppPlatform.current() if host is None else host
        except ValueError as error:
            reason = f"{cls.__name__} cannot run on this host: {error} Supported platforms:"
        else:
            if current in cls.supported_platforms:
                return None
            reason = f"{cls.__name__} does not support {current.display_name}; supported platforms:"
        supported_names = ", ".join(sorted(target.display_name for target in cls.supported_platforms))
        return f"{reason} {supported_names}."

    @classmethod
    def require_supported_platform(cls) -> AppPlatform:
        """Reject unsupported hosts before adapter-specific work begins."""
        current = AppPlatform.current()
        if error := cls.platform_support_error(current):
            raise ValueError(error)
        return current

    def __init__(
        self,
        bot: hikari.GatewayBot,
        activity_manager: Activity_Manager,
        cfg: ConfigT,
        stg: App_Settings | None = None,
        mod_cls: type[Mod] | None = None,
        modcf_cls: type[Mod_Config] | None = None,
    ) -> None:
        self.require_supported_platform()
        if not bot:
            raise ValueError("App missing bot")  # pyright: ignore[reportUnreachable]
        if not cfg:
            raise ValueError("App missing instance configuration")  # pyright: ignore[reportUnreachable]
        self.bot = bot
        self.cfg = cfg
        self.file_instances = cfg.apps_dir / "instances.json"
        self.name = cfg.name
        self.friendly = cfg.friendly_name or cfg.name.title()
        self.scope = cfg.scope
        configured_platforms = tuple(str(platform).strip().lower() for platform in self.name_platforms if str(platform).strip())
        if cfg.steam_update is not None and "steam" not in configured_platforms:
            configured_platforms = (*configured_platforms, "steam")
        self.name_platforms = configured_platforms
        if self.preferred_name_platform is None and cfg.steam_update is not None:
            self.preferred_name_platform = "steam"
        self.directory = cfg.directory
        self._update_guard = UpdateGuard(self.directory)
        self.chat_channel = hikari.Snowflake(cfg.chat_channel) if cfg.chat_channel else None
        self.chat_channels = tuple[Snowflake, ...](hikari.Snowflake(channel_id) for channel_id in cfg.chat_channels)
        self.chat_channel_override = hikari.Snowflake(cfg.chat_channel_override) if cfg.chat_channel_override else None
        self.chat_channel_overrides = tuple[Snowflake, ...](
            hikari.Snowflake(channel_id) for channel_id in cfg.chat_channel_overrides
        )
        self.chat_channel_source = cfg.chat_channel_source
        self.server_log = cfg.server_log_file
        self.dir_log = Path(config.DIR_LOG, self.name)
        self.dir_log.mkdir(exist_ok=True, parents=True)
        self.file_stdout, self.file_errout = (self.dir_log / name for name in CAPTURES)

        self.mods, self.mod_catalog = self._build_local_mods(mod_cls, modcf_cls)
        self.settings = self._settings_manager(stg) if stg else None
        self.activity_manager = activity_manager

        self.providers = []
        self.lifecycle_started_at = None
        self.runtime_fault = None
        self._unexpected_stop_exit_code = None
        try:
            self.proc_name = self.proc_name
        except AttributeError:
            self.proc_name = ""
        try:
            self.proc_cmd = self.proc_cmd
        except AttributeError:
            self.proc_cmd = []
        try:
            self.cmd_start = self.cmd_start
        except AttributeError:
            self.cmd_start = []
        self.config_file_read_level_override = cfg.config_file_read_level_override
        self.config_file_write_level_override = cfg.config_file_write_level_override
        self.save_file_write_level_override = cfg.save_file_write_level_override

        log.debug(f"{__name__} | {self.cmd_start=} @ {self.cmd_cwd=}")

    def _build_local_mods(
        self,
        mod_cls: type[Mod] | None,
        modcf_cls: type[Mod_Config] | None = None,
    ) -> tuple[Mod_Manager, ModCatalog] | tuple[None, None]:
        """Build the manager and its inventory together before exposing either."""
        if mod_cls is None:
            return None, None
        manager = Mod_Manager(self.cfg, mod_cls, modcf_cls or Mod_Config)
        manager.bind_app(self)
        return manager, ModCatalog((LocalModSource(manager),))

    def _settings_manager(self, settings: App_Settings) -> Settings_Manager:
        settings.register_reference_source("players", lambda: reference_ids(self.connected_player_names()))
        settings.register_reference_source("mods", self._mod_references)
        return Settings_Manager(self.cfg, settings)

    def _mod_references(self) -> Mapping[str, str]:
        # Some adapters add inventory sources after constructing their settings.
        if self.mod_catalog is None:
            raise ValueError("This instance has no mod inventory.")
        return {
            entry.reference.id: entry.friendly if entry.friendly == entry.name else f"{entry.friendly} ({entry.name})"
            for entry in self.mod_catalog.list_entries()
        }

    async def post_init(self) -> None:
        if self.save_import_pending:
            try:
                await self.recover_saves()
            except (OSError, ValueError, RuntimeError):
                # Keep other instances available. Launch and writes also check the journal.
                log.exception("Save recovery blocked for %s", self.name)
        if self.mod_catalog is not None:
            await self.mod_catalog.refresh()
        log.debug(f"{self.name}.__post_init__")

    @property
    def mod_capabilities(self) -> AppModCapabilities:
        return mod_capabilities_for_scope(self.scope)

    def add_mod_source(self, source: ModInventorySource) -> None:
        """Register an additional mod source during app setup."""

        sources = () if self.mod_catalog is None else self.mod_catalog.sources
        self.mod_catalog = ModCatalog((*sources, source))

    @property
    def published_client_pack_version(self) -> str | None:
        if not self.mod_capabilities.supports_client_pack:
            return None
        raw_version = self.cfg.client_pack_published_version
        if not isinstance(raw_version, str):
            return None
        published_version = raw_version.strip()
        return published_version or None

    @property
    def has_unpublished_client_pack_changes(self) -> bool:
        if self.published_client_pack_version is None:
            return False
        return self.cfg.client_pack_content_dirty

    @property
    def published_client_pack_text(self) -> str | None:
        return render_pack_text(
            pack_version=self.published_client_pack_version,
            has_unpublished_changes=self.has_unpublished_client_pack_changes,
        )

    def player_session_notice(
        self,
        *,
        action: PlayerSessionAction,
        source: RelayNoticeSource,
    ) -> PlayerSessionNotice:
        return PlayerSessionNotice(
            action=action,
            source=source,
        )

    @property
    def chat_relay_support(self) -> ChatRelaySupport:
        has_inbound: bool = self.am_receiver is not None
        has_outbound: bool = self.chat_relay_outbound
        if has_inbound and has_outbound:
            return ChatRelaySupport.BIDIRECTIONAL
        if has_inbound:
            return ChatRelaySupport.INBOUND
        if has_outbound:
            return ChatRelaySupport.OUTBOUND
        return ChatRelaySupport.NONE

    @property
    def supports_chat_relay(self) -> bool:
        return self.chat_relay_support is not ChatRelaySupport.NONE

    @property
    def supports_inbound_chat_relay(self) -> bool:
        return self.chat_relay_support.supports_inbound

    @property
    def supports_outbound_chat_relay(self) -> bool:
        return self.chat_relay_support.supports_outbound

    @property
    def supports_relay_system_notices(self) -> bool:
        return self.supports_inbound_chat_relay

    @property
    def manager_status_lines(self) -> tuple[str, ...]:
        return (
            f"scope: {self.scope}",
            f"version: {self.version_display}",
        )

    @property
    def version_display(self) -> str:
        if self.cfg.version is not None:
            return self.cfg.version.display_value
        return "none"

    @property
    def instance_config_overrides(self) -> Mapping[str, object]:
        overrides: dict[str, object] = {}
        if self.cfg.friendly_name is not None:
            overrides["friendly_name"] = self.cfg.friendly_name
        if self.cfg.notes is not None:
            overrides["notes"] = self.cfg.notes
        if not self.cfg.lifecycle_notice_started:
            overrides["lifecycle_notice_started"] = self.cfg.lifecycle_notice_started
        if not self.cfg.lifecycle_notice_stopped:
            overrides["lifecycle_notice_stopped"] = self.cfg.lifecycle_notice_stopped
        if not self.cfg.lifecycle_notice_crashed:
            overrides["lifecycle_notice_crashed"] = self.cfg.lifecycle_notice_crashed
        if self.relay_notice_player_session_enabled is False:
            overrides["relay_notice_player_session"] = False
        if self.relay_notice_player_death_enabled is False:
            overrides["relay_notice_player_death"] = False
        if self.relay_notice_progress_enabled is False:
            overrides["relay_notice_progress"] = False
        if self.relay_advancements_enabled is False:
            overrides["relay_advancements"] = False
        if self.cfg.disabled_activity_provider_ids:
            overrides["disabled_activity_provider_ids"] = list(self.cfg.disabled_activity_provider_ids)
        if self.cfg.version is not None:
            overrides["version"] = self.cfg.version.model_dump(mode="json", exclude_none=True)
        if self.cfg.client_pack_current_hash is not None:
            overrides["client_pack_current_hash"] = self.cfg.client_pack_current_hash
        if self.cfg.client_pack_published_hash is not None:
            overrides["client_pack_published_hash"] = self.cfg.client_pack_published_hash
            overrides["client_pack_published_version"] = self.cfg.client_pack_published_version
            overrides["client_pack_published_changelog"] = self.cfg.client_pack_published_changelog
        client_pack_releases = self.client_pack_releases
        if client_pack_releases:
            overrides["client_pack_releases"] = [
                release.model_dump(mode="json") for release in client_pack_releases
            ]
        # Instance overrides are merged. Empty lists must replace previously saved entries.
        if "client_pack_published_mods" in self.cfg.model_fields_set:
            overrides["client_pack_published_mods"] = [
                mod.model_dump(mode="json") for mod in self.cfg.client_pack_published_mods
            ]
        if self.cfg.client_pack_verified_hash is not None:
            overrides["client_pack_verified_hash"] = self.cfg.client_pack_verified_hash
        if self.cfg.client_pack_published_hash is not None or self.cfg.client_pack_content_dirty:
            overrides["client_pack_content_dirty"] = self.cfg.client_pack_content_dirty
            overrides["client_pack_name_changes"] = [
                change.model_dump(mode="json") for change in self.cfg.client_pack_name_changes
            ]
        if "client_pack_excluded_kubejs_scripts" in self.cfg.model_fields_set:
            overrides["client_pack_excluded_kubejs_scripts"] = list(
                self.cfg.client_pack_excluded_kubejs_scripts
            )
        if self.cfg.client_pack_metadata is not None:
            overrides["client_pack_metadata"] = self.cfg.client_pack_metadata.model_dump(mode="json")
        if self.cfg.steam_update is not None:
            overrides["steam_update"] = self.cfg.steam_update.model_dump(mode="json", exclude_none=True)
        if self.cfg.factorio_update is not None:
            overrides["factorio_update"] = self.cfg.factorio_update.model_dump(mode="json", exclude_none=True)
        if self.scope == "factorio":
            overrides["factorio_save_file"] = self.cfg.factorio_save_file
            overrides["factorio_create_fresh_world"] = self.cfg.factorio_create_fresh_world
            overrides["factorio_fresh_save_file"] = self.cfg.factorio_fresh_save_file
        if self.cfg.rcon_requires_online_players is not None:
            overrides["rcon_requires_online_players"] = self.cfg.rcon_requires_online_players
        if self.config_file_read_level_override is not None:
            overrides["config_file_read_level_override"] = self.config_file_read_level_override.name
        if self.config_file_write_level_override is not None:
            overrides["config_file_write_level_override"] = self.config_file_write_level_override.name
        if self.save_file_write_level_override is not None:
            overrides["save_file_write_level_override"] = self.save_file_write_level_override.name
        return overrides

    @property
    def install_profile(self) -> AppInstallProfile:
        return AppInstallProfile.STANDARD

    @property
    def steam_update_supported(self) -> bool:
        """Whether this installation permits independent Steam updates."""
        return True

    @property
    def update_info(self) -> AppUpdateInfo | None:
        if self.updater is None:
            return None
        return self.updater.info()

    @property
    def update_status(self) -> AppUpdateStatus | None:
        if self.updater is None:
            return None
        return self.updater.status(include_logs=False)

    _update_guard: UpdateGuard | None = None

    @property
    def update_guard(self) -> UpdateGuard:
        if self._update_guard is None:
            self._update_guard = UpdateGuard(self.directory)
        return self._update_guard

    @property
    def update_in_progress(self) -> bool:
        status = self.update_status
        return status is not None and status.running

    @property
    def supports_updates(self) -> bool:
        return self.updater is not None

    @property
    def update_progress(self) -> UpdateProgress | None:
        return UpdateProgress.current(self.update_status)

    @property
    def steam_game_server_login_token_status(self) -> SteamGameServerLoginTokenStatus | None:
        """Return non-secret Steam Game Server Login Token support and status."""

        return None

    def set_steam_game_server_login_token(self, token: str | None) -> None:
        """Set or clear this app's write-only Steam Game Server Login Token.

        Subclasses expose support through :attr:`steam_game_server_login_token_status`
        and implement the protected writer. They must never return, log, or include
        the raw token in an exception message.
        """

        if self.steam_game_server_login_token_status is None:
            raise ValueError(f"{self.friendly} does not support Steam Game Server Login Tokens.")
        normalised_token = None if token is None else normalise_steam_game_server_login_token(token)
        self._set_steam_game_server_login_token(normalised_token)

    def _set_steam_game_server_login_token(self, token: str | None) -> None:
        """Persist a normalised Steam Game Server Login Token, or clear it with ``None``."""

        del token
        raise NotImplementedError(
            f"{type(self).__name__} exposes Steam Game Server Login Token support but has no token writer."
        )

    def detect_installed_version(self) -> AppVersion | None:
        return None

    def create_steam_updater(self) -> SteamCmd_Update_Manager:
        return SteamCmd_Update_Manager(self)

    @contextlib.asynccontextmanager
    async def instance_deletion_guard(self) -> AsyncGenerator[None]:
        """Allow apps to exclude maintenance for the complete deletion operation."""
        yield

    @property
    def version_source(self) -> AppVersionSource:
        return AppVersionSource.STARTUP

    def apply_version(self, version: AppVersion | str | None, *, persist: bool) -> bool:
        normalised_version = normalise_app_version(version)
        if normalised_version is None or self.cfg.version == normalised_version:
            return False
        self.cfg.version = normalised_version
        if persist:
            self.persist_instance_config_overrides()
        return True

    def set_instance_config_change_handler(self, handler: Callable[["App"], None] | None) -> None:
        self._instance_config_change_handler = handler

    def persist_instance_config_overrides(self) -> None:
        if self._instance_config_change_handler is not None:
            self._instance_config_change_handler(self)
        self._name_changes_pending_persistence = False

    @contextlib.contextmanager
    def edit_instance_config(self) -> Generator[ConfigT]:
        """Persist field assignments together. Restore values and unset fields on failure."""
        previous = self.cfg.model_copy()
        try:
            yield self.cfg
            self.persist_instance_config_overrides()
        except Exception:
            for name in type(self.cfg).model_fields:
                value = cast(object, getattr(previous, name))
                if getattr(self.cfg, name) is not value:
                    setattr(self.cfg, name, value)
            self.cfg.model_fields_set.intersection_update(previous.model_fields_set)
            raise

    def publish_client_pack(
        self,
        content_hash: str,
        *,
        changelog: str,
        mods: Collection[ClientPackModSnapshot] | None = None,
        include_automatic: bool = True,
        configure_release: Callable[[ConfigT], None] | None = None,
    ) -> str:
        published_mods = None if mods is None else normalise_client_pack_mod_snapshots(mods)
        if include_automatic:
            changelog = client_pack_changelog(self.cfg, published_mods, changelog, include_automatic=True).changelog
        releases = list(self.client_pack_releases)
        published_version = self.cfg.client_pack_published_version
        if published_version is None or self.cfg.client_pack_published_hash != content_hash:
            published_version = next_client_pack_version(published_version)
        release = ClientPackRelease(version=published_version, changelog=changelog)
        for index, existing_release in enumerate(releases):
            if existing_release.version == published_version:
                releases[index] = release
                break
        else:
            releases.append(release)
        with self.edit_instance_config() as cfg:
            if configure_release is not None:
                configure_release(cfg)
            cfg.client_pack_current_hash = content_hash
            cfg.client_pack_published_version = published_version
            cfg.client_pack_published_hash = content_hash
            cfg.client_pack_published_changelog = release.changelog
            cfg.client_pack_releases = tuple(releases)
            if published_mods is not None:
                cfg.client_pack_published_mods = published_mods
            cfg.client_pack_name_changes = ()
            cfg.client_pack_content_dirty = False
        return published_version

    @property
    def next_client_pack_version(self) -> str:
        return next_client_pack_version(self.cfg.client_pack_published_version)

    @property
    def client_pack_releases(self) -> tuple[ClientPackRelease, ...]:
        if (
            self.cfg.client_pack_published_version is None
            or self.cfg.client_pack_published_changelog is None
        ):
            return self.cfg.client_pack_releases
        current_release = ClientPackRelease(
            version=self.cfg.client_pack_published_version,
            changelog=self.cfg.client_pack_published_changelog,
        )
        releases = list(self.cfg.client_pack_releases)
        for index, release in enumerate(releases):
            if release.version == current_release.version:
                releases[index] = current_release
                break
        else:
            releases.append(current_release)
        return tuple(releases)

    def record_client_pack_content_hash(self, content_hash: str) -> None:
        self.cfg.client_pack_current_hash = content_hash
        self.cfg.client_pack_content_dirty = (
            bool(self.cfg.client_pack_name_changes) or self.cfg.client_pack_published_hash != content_hash
        )
        self.persist_instance_config_overrides()

    def invalidate_client_pack_content(self) -> None:
        if self.cfg.client_pack_content_dirty:
            return
        self.cfg.client_pack_content_dirty = True
        self.persist_instance_config_overrides()

    def record_client_pack_name_change(self, group: NameGroup, *, previous_revision: str) -> None:
        """Keep one pending entry per changed pool, removing it when edits are reverted."""
        if not self.mod_capabilities.supports_client_pack or group.revision == previous_revision:
            return
        changes = {change.group_id: change for change in self.cfg.client_pack_name_changes}
        existing = changes.get(group.group_id)
        original_revision = previous_revision if existing is None else existing.original_revision
        if group.revision == original_revision:
            changes.pop(group.group_id)
        elif existing is None or existing.label != group.label:
            changes[group.group_id] = ClientPackNameChange(
                group_id=group.group_id, label=group.label, original_revision=original_revision,
            )
        updated_changes = tuple(sorted(changes.values(), key=lambda change: change.label.casefold()))
        if (
            updated_changes == self.cfg.client_pack_name_changes and self.cfg.client_pack_content_dirty
            and not self._name_changes_pending_persistence
        ):
            return
        self.cfg.client_pack_name_changes = updated_changes
        self.cfg.client_pack_content_dirty = True
        # A failed write must retain the original revision and retry on the next edit to the same pool.
        self._name_changes_pending_persistence = True
        self.persist_instance_config_overrides()

    def verify_published_client_pack(self) -> None:
        published_hash = self.cfg.client_pack_published_hash
        if (
            published_hash is None
            or self.cfg.client_pack_content_dirty
            or self.cfg.client_pack_current_hash != published_hash
            or self.cfg.client_pack_verified_hash == published_hash
        ):
            return
        self.cfg.client_pack_verified_hash = published_hash
        self.persist_instance_config_overrides()

    def set_activity_providers(self, providers: Sequence[AppActivityProvider]) -> None:
        self.providers = list(providers)

    @property
    def activity_providers(self) -> tuple[AppActivityProvider, ...]:
        try:
            app_providers = self.providers
        except AttributeError:
            self.providers = []
            return ()
        return tuple(app_providers)

    @classmethod
    def activity_provider_id(cls, provider: AppActivityProvider) -> str:
        return provider.provider_id

    @classmethod
    def activity_provider_label(cls, provider: AppActivityProvider) -> str:
        return provider.label

    @property
    def disabled_activity_provider_ids(self) -> tuple[str, ...]:
        configured_ids = self.cfg.disabled_activity_provider_ids
        known_ids = {self.activity_provider_id(provider).casefold() for provider in self.activity_providers}
        return tuple(
            provider_id
            for provider_id in configured_ids
            if provider_id.casefold() in known_ids
        )

    def activity_provider_enabled(self, provider: AppActivityProvider) -> bool:
        provider_id = self.activity_provider_id(provider)
        return provider_id.casefold() not in {item.casefold() for item in self.disabled_activity_provider_ids}

    @property
    def activity_provider_entries(self) -> tuple[AppActivityProviderEntry, ...]:
        return tuple(
            AppActivityProviderEntry(
                provider_id=self.activity_provider_id(provider),
                label=self.activity_provider_label(provider),
                enabled=self.activity_provider_enabled(provider),
            )
            for provider in self.activity_providers
        )

    async def activity_provider_entries_with_values(self) -> tuple[AppActivityProviderEntry, ...]:
        base_entries = self.activity_provider_entries
        if not base_entries or not self.check_running():
            return base_entries
        current_values = await asyncio.gather(
            *(self._activity_provider_current_value(provider) for provider in self.activity_providers)
        )
        detail_values = await asyncio.gather(
            *(self._activity_provider_detail_value(provider) for provider in self.activity_providers)
        )
        return tuple(
            AppActivityProviderEntry(
                provider_id=entry.provider_id,
                label=entry.label,
                enabled=entry.enabled,
                current_value=current_value,
                detail_value=detail_value,
            )
            for entry, current_value, detail_value in zip(base_entries, current_values, detail_values, strict=True)
        )

    async def _activity_provider_current_value(self, provider: AppActivityProvider) -> str | None:
        if not self.activity_provider_enabled(provider):
            return None
        try:
            raw_value = await provider.get()
        except Exception as xcp:
            log.warning(
                "App activity provider value failed: app=%s provider=%s error=%s",
                self.name,
                provider.provider_id,
                xcp,
            )
            return None
        if raw_value is None:
            return None
        current_value = raw_value.strip()
        return current_value or None

    async def _activity_provider_detail_value(self, provider: AppActivityProvider) -> str | None:
        if not self.activity_provider_enabled(provider):
            return None
        try:
            raw_value = await provider.detail()
        except Exception as xcp:
            log.warning(
                "App activity provider detail failed: app=%s provider=%s error=%s",
                self.name,
                provider.provider_id,
                xcp,
            )
            return None
        if raw_value is None:
            return None
        detail_value = raw_value.strip()
        return detail_value or None

    def register_enabled_activity_providers(self) -> None:
        for provider in self.activity_providers:
            if self.activity_provider_enabled(provider):
                self.activity_manager.register(provider)
            else:
                self.activity_manager.deregister(provider)

    def deregister_activity_providers(self) -> None:
        for provider in self.activity_providers:
            self.activity_manager.deregister(provider)

    def apply_disabled_activity_provider_ids(self, provider_ids: tuple[str, ...]) -> None:
        next_disabled_ids = tuple(provider_ids)
        current_entries = {entry.provider_id.casefold(): entry for entry in self.activity_provider_entries}
        unknown_provider_ids = [
            provider_id for provider_id in next_disabled_ids if provider_id.casefold() not in current_entries
        ]
        if unknown_provider_ids:
            raise ValueError(f"Unknown app activity providers: {', '.join(unknown_provider_ids)}.")
        self.cfg.disabled_activity_provider_ids = next_disabled_ids
        if not self.check_running():
            return
        self.register_enabled_activity_providers()

    @property
    def supports_rcon_console_actions(self) -> bool:
        return any(action.transport is ConsoleResponseSource.RCON for action in self.console_actions)

    @property
    def rcon_requires_online_players_enabled(self) -> bool | None:
        if not self.supports_rcon_console_actions:
            return None
        override = self.cfg.rcon_requires_online_players
        if override is None:
            return self.rcon_requires_online_players_default
        return override

    def apply_rcon_requires_online_players_enabled(self, enabled: bool) -> None:
        if self.rcon_requires_online_players_enabled is None:
            raise ValueError(f"{self.friendly} does not support RCON command gating.")
        self.cfg.rcon_requires_online_players = (
            None if enabled == self.rcon_requires_online_players_default else enabled
        )

    async def ensure_console_action_allowed(self, action: ConsoleAction) -> None:
        if action.transport is not ConsoleResponseSource.RCON:
            return
        if self.rcon_requires_online_players_enabled is not True:
            return
        player_snapshot = await self.player_count()
        if player_snapshot is None:
            raise RuntimeError(
                f"{self.friendly} player count is unavailable, so RCON commands are currently gated."
            )
        online_players, _player_capacity = player_snapshot
        if online_players > 0:
            return
        raise RuntimeError(f"{self.friendly} has no players online, so RCON commands are currently gated.")

    @property
    def relay_advancements_enabled(self) -> bool | None:
        return None

    @property
    def supports_relay_advancements(self) -> bool:
        return self.relay_advancements_enabled is not None

    def apply_relay_advancements_enabled(self, enabled: bool) -> None:
        del enabled
        raise ValueError(f"{self.friendly} does not support {self.relay_advancement_term.lower()} relay.")

    @property
    def relay_notice_player_session_enabled(self) -> bool | None:
        if not self.relay_notice_player_session_supported:
            return None
        return self.cfg.relay_notice_player_session

    def apply_relay_notice_player_session_enabled(self, enabled: bool) -> None:
        if not self.relay_notice_player_session_supported:
            raise ValueError(f"{self.friendly} does not support player session notices.")
        self.cfg.relay_notice_player_session = enabled

    @property
    def relay_notice_player_joined_enabled(self) -> bool | None:
        return self.relay_notice_player_session_enabled

    def apply_relay_notice_player_joined_enabled(self, enabled: bool) -> None:
        self.apply_relay_notice_player_session_enabled(enabled)

    @property
    def relay_notice_player_left_enabled(self) -> bool | None:
        return self.relay_notice_player_session_enabled

    def apply_relay_notice_player_left_enabled(self, enabled: bool) -> None:
        self.apply_relay_notice_player_session_enabled(enabled)

    @property
    def relay_notice_player_death_enabled(self) -> bool | None:
        if not self.relay_notice_player_death_supported:
            return None
        return self.cfg.relay_notice_player_death

    def apply_relay_notice_player_death_enabled(self, enabled: bool) -> None:
        if not self.relay_notice_player_death_supported:
            raise ValueError(f"{self.friendly} does not support death notices.")
        self.cfg.relay_notice_player_death = enabled

    @property
    def relay_notice_progress_enabled(self) -> bool | None:
        if not self.relay_notice_progress_supported:
            return None
        return self.cfg.relay_notice_progress

    def apply_relay_notice_progress_enabled(self, enabled: bool) -> None:
        if not self.relay_notice_progress_supported:
            raise ValueError(f"{self.friendly} does not support {self.relay_progress_notice_term.lower()} notices.")
        self.cfg.relay_notice_progress = enabled

    @property
    def relay_progress_notice_term(self) -> str:
        return self.relay_advancement_term

    def clear_runtime_fault(self) -> bool:
        if self.runtime_fault is None:
            return False
        self.runtime_fault = None
        return True

    def clear_unexpected_stop_exit_code(self) -> None:
        """Discard exit context retained from a previous launch attempt."""

        self._unexpected_stop_exit_code = None

    def _capture_unexpected_stop_exit_code(self, process: subprocess.Popen[str]) -> int | None:
        """Retain a completed process's exit code without retaining the process itself."""

        try:
            exit_code = process.poll()
        except Exception:
            log.exception("Failed to read inactive app exit code: %s", self.name)
            return None
        if exit_code is not None:
            self._unexpected_stop_exit_code = exit_code
        return exit_code

    def consume_unexpected_stop_exit_code(self) -> int | None:
        """Return and clear exit context collected during failed-start cleanup."""

        exit_code = self._unexpected_stop_exit_code
        self._unexpected_stop_exit_code = None
        return exit_code

    def record_runtime_fault(
        self,
        *,
        kind: AppRuntimeFaultKind,
        summary: str | None = None,
        code: AppRuntimeFaultCode | None = None,
        remediation: str | None = None,
    ) -> bool:
        next_fault = AppRuntimeFault(
            kind=kind,
            summary=summary,
            code=code,
            remediation=remediation,
        )
        if self.runtime_fault == next_fault:
            return False
        self.runtime_fault = next_fault
        return True

    @property
    def relay_advancement_term(self) -> str:
        return self.relay_advancement_terms.singular

    @property
    def relay_advancement_term_plural(self) -> str:
        return self.relay_advancement_terms.plural

    def lifecycle_relay_description_lines(
        self,
        *,
        started: bool,
        uptime: timedelta | None = None,
    ) -> tuple[str, ...]:
        del uptime
        if not started:
            return ()
        pack_text = self.published_client_pack_text
        if pack_text is None:
            return ()
        return (pack_text,)

    @property
    def public_map_url(self) -> str | None:
        return None

    @property
    def map_provider(self) -> MapProvider | None:
        return None

    @property
    def supports_map(self) -> bool:
        return self.map_provider is not None

    @property
    def map_annotations_path(self) -> Path:
        return self.directory / ".yukibot" / "map_annotations.json"

    @property
    def has_mod_manager(self) -> Mod_Manager:
        if self.mods:
            return self.mods
        else:
            raise _errors.UnsupportedModManager(self.friendly)

    @property
    def has_mod_catalog(self) -> ModCatalog:
        if self.mod_catalog is not None:
            return self.mod_catalog
        raise _errors.UnsupportedModManager(self.friendly)

    @property
    def console_actions(self) -> tuple[ConsoleAction, ...]:
        return ()

    def available_console_actions(self, actions: tuple[ConsoleAction, ...]) -> tuple[ConsoleAction, ...]:
        try:
            raw_version = self.cfg.version
        except AttributeError:
            raw_version = None
        app_version = normalise_app_version(raw_version)
        return tuple(action for action in actions if action.supports_app_version(app_version))

    @property
    def supports_console_actions(self) -> bool:
        return bool(self.console_actions)

    @property
    def supports_settings(self) -> bool:
        return self.settings is not None

    @property
    def highest_setting_power_level(self) -> Power_Level | None:
        if self.settings is None:
            return None
        return max((setting.power_level for setting in self.settings.app.available_options), default=None)

    def _config_levels(self) -> tuple[Power_Level, Power_Level]:
        read = self.config_file_read_level_override
        write = self.config_file_write_level_override
        if read is None or write is None:
            highest = self.highest_setting_power_level
            if read is None:
                read = highest if highest is not None else Power_Level.sudo
            if write is None:
                write = highest if highest is not None else Power_Level.root
        return read, write

    @property
    def config_file_read_level(self) -> Power_Level:
        return self._config_levels()[0]

    @property
    def config_file_write_level(self) -> Power_Level:
        return self._config_levels()[1]

    @property
    def lowest_config_file_read_level(self) -> Power_Level:
        return self.config_files(Power_Level.root, discover=False).lowest_read_level

    def config_file_read_level_for_root(self, root_id: str) -> Power_Level:
        files = self.config_files(Power_Level.root)
        return files.root(root_id).read_level(files.default_read_level)

    def config_file_write_level_for_root(self, root_id: str) -> Power_Level:
        files = self.config_files(Power_Level.root)
        return files.root(root_id).write_level(files.default_write_level)

    save_policy: ClassVar[SavePolicy | None] = None

    @property
    def save_storage_root(self) -> Path:
        return self.directory

    @property
    def save_import_pending(self) -> bool:
        return (
            self.save_policy is not None and self.save_policy.format is not SaveFormat.LIVE
            and pending_import(self.directory)
        )

    async def recover_saves(self) -> None:
        async with self.save_mutation_guard():
            await run_blocking_owned(lambda: recover_save_import(self.directory, self.save_storage_root))
            if self.settings is not None:
                # Recovery can replace a world without changing the file that selects it.
                await run_blocking_owned(self.settings.refresh_from_disk, force=True)

    @contextlib.contextmanager
    def reserve_save_settings(self) -> Generator[None]:
        """A raw config edit may change the active save or write inside the world."""
        if self.settings is not None:
            with self.settings.reserve_storage():
                yield
            return
        if self.save_import_pending:
            raise SaveRecoveryError(RECOVERY_REQUIRED)
        if not self._storage_lock.acquire(blocking=False):
            raise RuntimeError("A storage change is already in progress.")
        try:
            yield
        finally:
            self._storage_lock.release()

    @cached_property
    def _storage_lock(self) -> Lock:
        return Lock()

    def configured_save_ids(self, entries: Sequence[AppSaveEntry]) -> frozenset[str]:
        policy = self.save_policy
        manager = self.settings
        if manager is None or policy is None or not policy.setting_key:
            return frozenset()
        setting = manager.app.get_setting(policy.setting_key)
        selection = setting.value if setting is not None else None
        if not isinstance(selection, str):
            return frozenset()
        return frozenset(entry.id for entry in entries if entry.selection == selection)

    def prepare_save_archive(self, archive: Path | BinaryIO, *, directory: Path, name: str) -> PreparedSave:
        """Extract the request spool directly into an owned staging directory."""
        del archive, directory, name
        raise ValueError(f"{self.friendly} does not support extracted save archives.")

    def prepare_save_import(self, files: tuple[Path, ...]) -> PreparedSave:
        del files
        raise ValueError(f"{self.friendly} does not support filesystem save imports.")

    @contextlib.asynccontextmanager
    async def save_mutation_guard(self) -> AsyncGenerator[None]:
        """Keep filesystem installs and deletions exclusive with game maintenance."""
        with self.updater.reserve_save_storage() if self.updater else contextlib.nullcontext():
            if self.check_running():
                raise RuntimeError("Stop the server before changing saves.")
            yield

    @property
    def save_file_roots(self) -> tuple[AppSaveRoot, ...]:
        return ()

    @property
    def supports_save_files(self) -> bool:
        return self.save_policy is not None

    def list_save_files(self) -> tuple[AppSaveEntry, ...]:
        return list_app_save_files(self.save_file_roots)

    async def list_save_files_async(self) -> tuple[AppSaveEntry, ...]:
        return await run_blocking_owned(self.list_save_files)

    def save_entry(self, file_id: str) -> AppSaveEntry:
        for entry in self.list_save_files():
            if entry.id == file_id:
                return entry
        raise FileNotFoundError(f"Unknown save: {file_id}")

    def resolve_save_file(self, file_id: str) -> Path:
        path = self.save_entry(file_id).path
        if path is None:
            raise FileNotFoundError(f"Missing save file: {file_id}")
        return path

    async def download_save_content(self, file_id: str) -> tuple[str, bytes] | None:
        del file_id
        return None

    async def download_save_archive(self, file_id: str, *, portable: bool = True) -> tuple[str, Path] | None:
        """Use the game's archive layout, optionally including companion data."""
        del file_id, portable
        return None

    @property
    def save_file_write_level(self) -> Power_Level:
        if self.save_file_write_level_override is not None:
            return self.save_file_write_level_override
        return Power_Level.sudo

    async def upload_live_save(self, source: Path) -> None:
        del source
        raise ValueError(f"{self.friendly} does not support live save uploads.")

    def delete_reviewed_save(self, save: AppSaveEntry) -> None:
        if self.save_policy is None or not self.save_policy.can_delete or save.path is None:
            raise ValueError(f"{self.friendly} does not support filesystem save deletion.")
        if self.save_import_pending:
            raise SaveRecoveryError(RECOVERY_REQUIRED)
        if self.check_running():
            raise RuntimeError("Stop the server before deleting saves.")
        if save.id in self.configured_save_ids((save,)):
            raise ValueError("Select another save before deleting the configured save.")
        delete_save(self.save_storage_root, save.path, save.storage_revision)

    def delete_save_file(self, *, file_id: str) -> AppSaveEntry:
        if self.check_running():
            raise ValueError("Stop the server before deleting saves.")
        save = self.save_entry(file_id)
        self.delete_reviewed_save(save)
        return save

    async def delete_reviewed_save_async(self, save: AppSaveEntry) -> None:
        await run_blocking_owned(self.delete_reviewed_save, save)

    @property
    def supports_blueprints(self) -> bool:
        return False

    @property
    def default_blueprint_session_name(self) -> str | None:
        return None

    def list_blueprint_files(self) -> tuple[AppBlueprintEntry, ...]:
        raise ValueError(f"{self.friendly} does not support blueprint files.")

    def upload_blueprint_file(
        self,
        *,
        session_name: str,
        upload_name: str,
        source_path: Path,
        actor_user_id: int,
        config_upload_name: str | None = None,
        config_source_path: Path | None = None,
    ) -> AppBlueprintEntry:
        del session_name, upload_name, source_path, actor_user_id, config_upload_name, config_source_path
        raise ValueError(f"{self.friendly} does not support blueprint uploads.")

    def delete_blueprint_file(
        self,
        *,
        file_id: str,
        actor_user_id: int,
        actor_is_sudo: bool,
    ) -> AppBlueprintEntry:
        del file_id, actor_user_id, actor_is_sudo
        raise ValueError(f"{self.friendly} does not support blueprint deletion.")

    @property
    def config_file_roots(self) -> tuple[AppConfigFileRoot, ...]:
        return ()

    @property
    def config_access_roots(self) -> tuple[AppConfigFileRoot, ...]:
        """Roots that determine Configs availability and the lowest read level in app listings."""
        return self.config_file_roots

    @property
    def supports_config_files(self) -> bool:
        return bool(self.config_access_roots)

    def config_files(self, level: Power_Level, *, discover: bool = True) -> ConfigFiles:
        """Resolve dynamic roots only when accessing the files themselves."""
        read, write = self._config_levels()
        return ConfigFiles(
            self.config_file_roots if discover else self.config_access_roots, read, write, level,
            refresh_settings=self.settings.refresh_from_config if self.settings else None,
            settings_warning=self.settings.app.config_warning if self.settings else None,
            instance_directory=self.directory.absolute(),
        )

    @contextlib.contextmanager
    def reserve_config_files(self, level: Power_Level) -> Generator[ConfigFiles]:
        with self.reserve_save_settings():
            yield self.config_files(level)

    def read_config_file(self, file_id: str) -> ConfigDocument:
        return self.config_files(Power_Level.root).read(file_id)

    def write_config_file(self, file_id: str, content: str) -> ConfigDocument:
        """Trusted game-side write. Interactive writes require the reviewed revision."""
        with self.reserve_config_files(Power_Level.root) as files:
            return files.write(file_id, content, revision=None)

    def read_stdout_tail(self, *, max_lines: int = 200, max_bytes: int | None = None) -> AppStdoutTail:
        if max_bytes is None or not 0 < max_bytes <= LOG_PREVIEW_BYTES or max_lines < 1:
            return self._read_log_tail(self.file_stdout, max_lines=max_lines, max_bytes=max_bytes)
        # Bound retention to one preview per app. Pin the same file for the stamp and read across rotation.
        try:
            with self.file_stdout.open("rb") as handle:
                stamp = FileStamp.from_stat(os.fstat(handle.fileno()))
                key = stamp, max_lines, max_bytes
                cached = self._stdout_tail_cache
                if cached is not None and cached[0] == key:
                    return cached[1]
                tail = read_log_tail(handle, max_lines=max_lines, max_bytes=max_bytes, end=stamp.size)
                self._stdout_tail_cache = key, tail
                return tail
        except FileNotFoundError:
            self._stdout_tail_cache = None
            return AppStdoutTail(lines=(), truncated=False)

    def read_stderr_tail(self, *, max_lines: int = 200) -> AppStdoutTail:
        return self._read_log_tail(self.file_errout, max_lines=max_lines)

    @staticmethod
    def _read_log_tail(path: Path, *, max_lines: int, max_bytes: int | None = None) -> AppStdoutTail:
        try:
            return read_log_tail(path, max_lines=max_lines, max_bytes=max_bytes)
        except FileNotFoundError:
            return AppStdoutTail(lines=(), truncated=False)

    @property
    def listening_port_claims(self) -> tuple[AppPortClaim, ...]:
        """Return the host-wide listener ports reserved while this app is active."""

        return ()

    @property
    def is_started(self) -> bool:
        return self._running

    @abstractmethod
    async def start(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def stop(self) -> bool:
        raise NotImplementedError

    async def kill(self) -> bool:
        self._running = False
        await self._terminate()
        return True

    async def handle_unexpected_stop(self) -> None:
        self._running = False
        process = self.process
        if process is not None and self._capture_unexpected_stop_exit_code(process) is not None:
            await self._release_exited_process(process)

    async def _release_exited_process(self, process: subprocess.Popen[str]) -> None:
        """Drain the old process without detaching a replacement launched during cleanup."""
        if self.process is not process:
            return
        try:
            await self._drain_stderr_task()
        finally:
            if self.process is process:
                self.process = None

    def diagnose_unexpected_stop(self) -> AppRuntimeFault | None:
        """Return a recognised, safe diagnosis after output has been fully drained."""

        return None

    def fallback_unexpected_stop_fault(self) -> AppRuntimeFault:
        """Return the safe generic fault used for an unrecognised external exit."""

        return AppRuntimeFault(
            kind=AppRuntimeFaultKind.UNEXPECTED_EXIT,
            summary="The server process stopped unexpectedly.",
            remediation="Review the console output.",
        )

    async def player_count(self) -> tuple[int, int] | None:
        return None

    def connected_player_names(self) -> tuple[str, ...]:
        return ()

    async def _tee(self, stream: IO[str] | None, dest: Path, label: str):
        if not stream:
            return
        with dest.open("w") as f:
            while line := await run_blocking(stream.readline):
                if not line:
                    break
                f.write(line)
                f.flush()
                if not config.SILENT_DEBUG:
                    log.debug(f"{label}: {line.strip()}")

    @property
    def resolved_cmd_cwd(self) -> Path:
        return self.cmd_cwd or self.directory

    def log_launch_context(self) -> None:
        log.info(
            "Launch config for %s: scope=%s directory=%s cwd=%s cmd_start=%s join_host=%s join_port=%s api_host=%s api_port=%s server_log=%s stdout_log=%s stderr_log=%s",
            self.name,
            self.scope,
            self.directory,
            self.resolved_cmd_cwd,
            self.cmd_start,
            self.cfg.join_host,
            self.cfg.join_port,
            self.cfg.api_host,
            self.cfg.api_port,
            self.server_log,
            self.file_stdout,
            self.file_errout,
        )

    def launch_environment(self) -> Mapping[str, str]:
        """Return environment overrides required by this app's process."""

        return {}

    def _process_environment(self) -> Mapping[str, str]:
        environment = os.environ.copy()
        environment.update(self.launch_environment())
        return environment

    async def _launch_process(self):
        self.require_supported_platform()
        self.log_launch_context()
        environment = self._process_environment()
        try:
            self.process = subprocess.Popen(
                self.cmd_start,
                cwd=self.resolved_cmd_cwd,
                stdout=subprocess.PIPE if self.pipe_stdout else subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE,
                start_new_session=True,
                text=True,
                encoding=config.STR_ENCODE,
                shell=self.shell,
                env=environment,
            )
        except Exception as xcp:
            log.error("Failed to launch %s: error_type=%s", self.name, type(xcp).__name__)
            raise
        log.info("Launched %s with pid=%s", self.name, self.process.pid)
        self._stderr_task = asyncio.create_task(self._tee(self.process.stderr, self.file_errout, "STDERR"))

    async def _prelaunch_tasks(self):
        self.act_err_counts = {}

    async def _postlaunch_tasks(self): ...

    def schedule_log_maintenance(self) -> None:
        """Serialize compression and expiry without delaying game startup."""
        self._log_maintenance_requested = True
        if self._log_maintenance is None or self._log_maintenance.done():
            self._log_maintenance = asyncio.create_task(self._maintain_captures())

    async def _maintain_captures(self) -> None:
        while self._log_maintenance_requested:
            self._log_maintenance_requested = False
            try:
                await run_blocking(maintain_captures, self.dir_log, self.cfg.logs)
            except OSError:
                log.exception("Failed to maintain archived captures for %s", self.name)

    async def _std_launch(self):
        self.require_supported_platform()
        await self._prelaunch_tasks()
        self.active_game_log = None
        await run_blocking(rotate_captures, self.dir_log)
        self.schedule_log_maintenance()
        await self._launch_process()
        await self._postlaunch_tasks()

    async def wait_for_ready_event(
        self,
        ready_event: asyncio.Event,
        *,
        timeout_seconds: float,
        ready_label: str,
        failure_reason: Callable[[], str | None] | None = None,
    ) -> None:
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while True:
            if failure_reason is not None and (reason := failure_reason()) is not None:
                raise RuntimeError(reason)
            if not self.check_running():
                raise RuntimeError(f"{self.name} stopped before reporting {ready_label}.")
            if ready_event.is_set():
                break
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError(f"{self.name} did not report {ready_label} within {timeout_seconds:.0f}s.")
            await asyncio.sleep(1)
        log.info("%s reported %s.", self.name, ready_label)

    async def _drain_stderr_task(self, timeout_seconds: float = 1.0) -> None:
        task = self._stderr_task
        if task is None or task.done():
            return

        current_loop = asyncio.get_running_loop()
        task_loop = task.get_loop()
        if task_loop is not current_loop:
            deadline = current_loop.time() + timeout_seconds
            while not task.done():
                if current_loop.time() >= deadline:
                    log.warning("%s stderr reader did not finish in time; cancelling it.", self.name)
                    if not task_loop.is_closed():
                        task_loop.call_soon_threadsafe(task.cancel)
                    return
                await asyncio.sleep(0.05)
            return

        try:
            await asyncio.wait_for(asyncio.shield(task), timeout_seconds)
        except asyncio.TimeoutError:
            log.warning(f"{self.name} stderr reader did not finish in time; cancelling it.")
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _cancel_background_task(
        self,
        task: asyncio.Task[object] | None,
        *,
        label: str,
        timeout_seconds: float = 1.0,
    ) -> None:
        if task is None or task.done():
            return

        current_loop = asyncio.get_running_loop()
        task_loop = task.get_loop()
        if task_loop is not current_loop:
            deadline = current_loop.time() + timeout_seconds
            if not task_loop.is_closed():
                task_loop.call_soon_threadsafe(task.cancel)
            while not task.done():
                if current_loop.time() >= deadline:
                    log.warning("%s %s did not finish in time after cross-loop cancellation.", self.name, label)
                    return
                await asyncio.sleep(0.05)
            return

        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout_seconds)
        except asyncio.TimeoutError:
            log.warning("%s %s did not finish in time after cancellation.", self.name, label)
        except asyncio.CancelledError:
            pass

    async def _request_process_exit(self, request: Callable[[subprocess.Popen[str]], None]) -> bool:
        return await self._request_async_process_exit(lambda process: run_blocking(request, process))

    async def _request_async_process_exit(self, request: Callable[[subprocess.Popen[str]], Awaitable[None]]) -> bool:
        """Keep output readers active while the server saves and exits. Return False for forced cleanup."""
        process = self.process
        if process is None:
            return False

        if process.poll() is None:
            timeout = self.graceful_stop_timeout_seconds
            try:
                # A hung server can block the shutdown command itself on a full input pipe.
                async with asyncio.timeout(timeout):
                    await request(process)
                    await run_blocking(process.wait, timeout)
            except (TimeoutError, subprocess.TimeoutExpired):
                log.warning("%s did not stop within %gs.", self.name, timeout)
                return self.process is not process
            except (OSError, ValueError) as error:
                # The process can exit between the liveness check and the request.
                if process.poll() is None:
                    log.warning("Could not request shutdown for %s: %s", self.name, error)
                    return False

        await self._release_exited_process(process)
        return True

    async def _terminate(self):
        if self.process is None and not self.proc_name:
            log.info(f"{self.name} already terminated, skipping.")
            return
        process = self.process
        if process is not None:
            log.info(f"Terminating {self.name} via stored process")

            try:
                self._signal_stored_process(process, force=False)
                await run_blocking(process.wait, 5)
                await self._drain_stderr_task()
            except Exception as xcp:
                log.warning("Termination failed for %s: error_type=%s", self.name, type(xcp).__name__)

            for _ in range(10):
                if process.poll() is not None:
                    break
                await asyncio.sleep(0.3)
            else:
                try:
                    self._signal_stored_process(process, force=True)
                    await run_blocking(process.wait, 5)
                    await self._drain_stderr_task()
                    log.warning(f"{self.name} kill escalation")
                except Exception as xcp:
                    log.warning("Kill escalation failed for %s: error_type=%s", self.name, type(xcp).__name__)
            if self.process is process:
                self.process = None

        if not self.proc_name:
            log.warning("No process name specified for process scan")
            return

        await run_blocking(self._terminate_leftover_processes_sync)

    def _signal_stored_process(self, process: subprocess.Popen[str], *, force: bool) -> None:
        signal_app_process(process, group=self.uses_process_group_termination, force=force)

    def _terminate_leftover_processes_sync(self) -> None:
        if not self.proc_name:
            log.warning("No process name specified for process scan")
            return

        log.info(f"Scanning for leftover {self.proc_name} processes")
        expected_process_name = self.proc_name.casefold()
        expected_command_parts = tuple(part.casefold() for part in self.proc_cmd if part)
        for proc in psutil.process_iter(attrs=["name", "pid", "cmdline", "cwd"]):
            process_name: str | None = None
            process_id: int | None = None
            try:
                raw_name = proc.info.get("name")
                raw_cmdline = proc.info.get("cmdline")
                if not isinstance(raw_name, str) or not isinstance(raw_cmdline, list):
                    continue
                process_name = raw_name
                raw_process_id = proc.info.get("pid")
                process_id = raw_process_id if type(raw_process_id) is int else None
                command_line = tuple(str(argument).casefold() for argument in cast(list[object], raw_cmdline))
                raw_cwd = proc.info.get("cwd")
                process_cwd = raw_cwd if isinstance(raw_cwd, str) else None
                if expected_process_name not in raw_name.casefold() or not self._matches_leftover_process(
                    command_line=command_line,
                    expected_command_parts=expected_command_parts,
                    process_cwd=process_cwd,
                ):
                    continue
                log.info("Force-stopping stray process: name=%s pid=%s", process_name, process_id)
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except psutil.TimeoutExpired:
                    log.warning(
                        "Force-killing unresponsive stray process: name=%s pid=%s",
                        process_name,
                        process_id,
                    )
                    proc.kill()
                    proc.wait(timeout=5)

            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            except Exception as xcp:
                log.warning(
                    "Failed to stop stray process: name=%s pid=%s error_type=%s",
                    process_name,
                    process_id,
                    type(xcp).__name__,
                )

    def _matches_leftover_process(
        self,
        *,
        command_line: tuple[str, ...],
        expected_command_parts: tuple[str, ...],
        process_cwd: str | None,
    ) -> bool:
        if not all(
            any(command_part in argument for argument in command_line)
            for command_part in expected_command_parts
        ):
            return False
        if not self.match_leftover_cwd:
            return True
        if not process_cwd:
            return False
        try:
            return self.resolved_cmd_cwd.samefile(process_cwd)
        except OSError:
            return False

    def check_running(self) -> bool:
        process = self.process
        return process is not None and process.poll() is None

    def __str__(self) -> str:
        if self.directory.name != self.scope:
            house = f"{self.directory.name}[{self.scope}]"
        else:
            house = self.scope
        return f"<App {self.name} @ {house} | {self.cfg.enabled_txt}>"

    def __repr__(self) -> str:
        return self.__str__()

    def _simple_str(self) -> str:
        if self.directory.name != self.scope:
            house = f"{self.directory.name}[{self.scope}]"
        else:
            house = self.scope
        return f"<{house}.{self.friendly}>"


# AiviA APasz
