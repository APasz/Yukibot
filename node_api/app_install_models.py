"""Installation wire contracts shared by node services and standalone browser APIs."""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Final, cast

from pydantic import (
    AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationInfo,
    field_validator, model_validator,
)

from _errors import require_type
from apps._install_types import (
    AppInstallInput, AppInstallProfile, DEFAULT_INSTANCE_KEY, MINECRAFT_LOADERS, CredentialScope, InstallCredentialKind,
    InstallableLoader, InstallPort, MinecraftInstallOptions, MinecraftJava, MinecraftLoader, minecraft_java_versions,
    optional_install_port, require_loader_support, require_minecraft_options, validate_java_versions,
)

_LOADERS = TypeAdapter(tuple[InstallableLoader, ...])
_JAVA_VERSIONS = TypeAdapter(tuple[MinecraftJava, ...])
_OPTIONAL_LOADER = TypeAdapter(InstallableLoader | None)


class NodeAppInstallState(enum.StrEnum):
    QUEUED = "queued"
    INSTALLING = "installing"
    REGISTERING = "registering"
    CANCEL_REQUESTED = "cancel_requested"
    READY = "ready"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def running(self) -> bool:
        return self in {
            NodeAppInstallState.QUEUED,
            NodeAppInstallState.INSTALLING,
            NodeAppInstallState.REGISTERING,
            NodeAppInstallState.CANCEL_REQUESTED,
        }


class NodeAppInstallInputKind(enum.StrEnum):
    TEXT = "text"
    PASSWORD = "password"

    @classmethod
    def for_input(cls, key: AppInstallInput) -> NodeAppInstallInputKind:
        return cls.PASSWORD if key.is_secret else cls.TEXT


@dataclass(frozen=True, slots=True)
class NodeAppInstallBranch:
    branch_id: str
    label: str
    minecraft_loaders: tuple[InstallableLoader, ...] = field(default_factory=tuple)
    java_versions: tuple[MinecraftJava, ...] = field(default_factory=tuple)

    @classmethod
    def native(cls, scope: str, branch_id: str, label: str) -> "NodeAppInstallBranch":
        if scope != "minecraft":
            return cls(branch_id, label)
        return cls(branch_id, label, tuple(MINECRAFT_LOADERS.get(branch_id, ())), minecraft_java_versions(branch_id))

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallBranch":
        return cls(
            branch_id=_required_text(payload, "branch_id", label="install branch id"),
            label=_required_text(payload, "label", label="install branch label"),
            minecraft_loaders=_LOADERS.validate_python(payload["minecraft_loaders"]) if "minecraft_loaders" in payload else (),
            java_versions=_JAVA_VERSIONS.validate_python(payload.get("java_versions", ())),
        )

    def to_mapping(self) -> dict[str, object]:
        payload: dict[str, object] = {"branch_id": self.branch_id, "label": self.label}
        if self.minecraft_loaders:
            payload["minecraft_loaders"] = [loader.value for loader in self.minecraft_loaders]
        if self.java_versions:
            payload["java_versions"] = list(self.java_versions)
        return payload


@dataclass(frozen=True, slots=True)
class NodeAppInstallField:
    key: AppInstallInput
    label: str
    kind: NodeAppInstallInputKind
    required: bool
    help_text: str | None = None
    action_label: str | None = None
    action_url: str | None = None
    game_server_login_token_app_id: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", AppInstallInput(self.key))
        if self.kind is not NodeAppInstallInputKind.for_input(self.key):
            raise ValueError("Install field type does not match the input.")
        if (self.action_label is None) != (self.action_url is None):
            raise ValueError("Install field actions require both a label and URL.")
        app_id = self.game_server_login_token_app_id
        if app_id is None:
            return
        if self.key != AppInstallInput.GAME_SERVER_LOGIN_TOKEN.value:
            raise ValueError(
                "Only Steam Game Server Login Token fields may define a Steam app ID."
            )
        if type(app_id) is not int or app_id <= 0:
            raise ValueError(
                "Steam Game Server Login Token app ID must be a positive integer."
            )

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallField":
        raw_kind = _required_text(payload, "kind", label="install field kind")
        try:
            kind = NodeAppInstallInputKind(raw_kind)
        except ValueError as xcp:
            raise ValueError("Install field kind is invalid.") from xcp
        key = _required_text(payload, "key", label="install field key")
        try:
            input_key = AppInstallInput(key)
        except ValueError as xcp:
            raise ValueError("Install field is not supported.") from xcp
        raw_required = payload.get("required")
        if not isinstance(raw_required, bool):
            raise ValueError("Install field required flag is invalid.")
        return cls(
            key=input_key,
            label=_required_text(payload, "label", label="install field label"),
            help_text=_optional_text(
                payload.get("help_text"), label="install field help text"
            ),
            action_label=_optional_text(
                payload.get("action_label"), label="install field action label"
            ),
            action_url=_optional_text(
                payload.get("action_url"), label="install field action URL"
            ),
            game_server_login_token_app_id=_optional_positive_integer(
                payload.get("game_server_login_token_app_id"),
                label="Steam Game Server Login Token app ID",
            ),
            kind=kind,
            required=raw_required,
        )

    def to_mapping(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "key": self.key,
            "label": self.label,
            "kind": self.kind.value,
            "required": self.required,
        }
        if self.help_text is not None:
            payload["help_text"] = self.help_text
        if self.action_label is not None:
            payload["action_label"] = self.action_label
        if self.action_url is not None:
            payload["action_url"] = self.action_url
        if self.game_server_login_token_app_id is not None:
            payload["game_server_login_token_app_id"] = (
                self.game_server_login_token_app_id
            )
        return payload


@dataclass(frozen=True, slots=True)
class NodeAppInstallProfile:
    profile: AppInstallProfile
    label: str
    steam_branch_id: str | None = None
    game_version: str | None = None
    overhaul_version: str | None = None

    def __post_init__(self) -> None:
        if not self.label.strip():
            raise ValueError("Install profiles require a label.")
        release_values = (
            self.steam_branch_id,
            self.game_version,
            self.overhaul_version,
        )
        if self.profile is AppInstallProfile.STANDARD:
            if any(value is not None for value in release_values):
                raise ValueError(
                    "The standard profile must not override release selection."
                )
        elif not all(
            isinstance(value, str) and value.strip() for value in release_values
        ):
            raise ValueError(
                "Overhaul profiles require compatible game and overhaul release information."
            )

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallProfile":
        return cls(
            profile=AppInstallProfile(
                _required_text(payload, "profile", label="installation profile")
            ),
            label=_required_text(payload, "label", label="installation profile label"),
            steam_branch_id=_optional_text(
                payload.get("steam_branch_id"), label="profile Steam branch"
            ),
            game_version=_optional_text(
                payload.get("game_version"), label="profile game version"
            ),
            overhaul_version=_optional_text(
                payload.get("overhaul_version"), label="profile overhaul version"
            ),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "profile": self.profile.value,
            "label": self.label,
            "steam_branch_id": self.steam_branch_id,
            "game_version": self.game_version,
            "overhaul_version": self.overhaul_version,
        }


STANDARD_INSTALL_PROFILES: Final = (
    NodeAppInstallProfile(profile=AppInstallProfile.STANDARD, label=AppInstallProfile.STANDARD.display_name),
)


@dataclass(frozen=True, slots=True)
class NodeAppInstallRecipe:
    scope: str
    label: str
    default_port: int | None
    default_branch_id: str | None
    branches: tuple[NodeAppInstallBranch, ...]
    fields: tuple[NodeAppInstallField, ...] = ()
    default_instance_key: str = DEFAULT_INSTANCE_KEY
    default_subfolder: str = ""
    profiles: tuple[NodeAppInstallProfile, ...] = STANDARD_INSTALL_PROFILES

    def __post_init__(self) -> None:
        # Native catalogue entries have no release data until the user selects the game.
        if bool(self.branches) != (self.default_branch_id is not None):
            raise ValueError("An install recipe needs a default when it lists releases.")
        branches_by_id = {
            branch.branch_id.casefold(): branch for branch in self.branches
        }
        if len(branches_by_id) != len(self.branches):
            raise ValueError("Install recipe branches must be unique.")
        for branch in self.branches:
            if not branch.minecraft_loaders and not branch.java_versions:
                continue
            MinecraftLoader.validate_scope(self.scope)
            validate_java_versions(branch.branch_id, branch.java_versions)
            if len(set(branch.minecraft_loaders)) != len(branch.minecraft_loaders):
                raise ValueError("Minecraft loaders must be unique.")
            for loader in branch.minecraft_loaders:
                require_loader_support(branch.branch_id, loader)
        if self.default_branch_id is not None:
            default_branch = branches_by_id.get(self.default_branch_id.casefold())
            if default_branch is None:
                raise ValueError("Install recipe default branch is not available.")
            object.__setattr__(self, "default_branch_id", default_branch.branch_id)
        if len({install_field.key for install_field in self.fields}) != len(
            self.fields
        ):
            raise ValueError("Install recipe fields must be unique.")
        require_type(self.default_instance_key, str, "Install default instance key must be text.")
        default_instance_key = self.default_instance_key.strip()
        if not default_instance_key:
            raise ValueError("Install default instance key must not be empty.")
        require_type(self.default_subfolder, str, "Install default subfolder must be text.")
        default_subfolder = (
            self.default_subfolder.strip() or f"{self.scope}-{default_instance_key}"
        )
        object.__setattr__(self, "default_instance_key", default_instance_key)
        object.__setattr__(self, "default_subfolder", default_subfolder)
        profile_ids = tuple(profile.profile for profile in self.profiles)
        if AppInstallProfile.STANDARD not in profile_ids or len(
            set(profile_ids)
        ) != len(profile_ids):
            raise ValueError("Install profiles must be non-empty and unique.")
        for profile in profile_ids:
            profile.validate_scope(self.scope)

    def install_profile(self, profile_id: AppInstallProfile) -> NodeAppInstallProfile:
        for profile in self.profiles:
            if profile.profile is profile_id:
                return profile
        raise ValueError("The selected installation profile is not available.")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallRecipe":
        scope = _required_text(payload, "scope", label="install scope")
        default_port = optional_install_port(payload.get("default_port"), label="Default port")
        raw_branches = _mapping_sequence(
            payload.get("branches"), label="install branches"
        )
        raw_fields = _mapping_sequence(
            payload.get("fields", ()), label="install fields"
        )
        branches = tuple(
            NodeAppInstallBranch.from_mapping(branch) for branch in raw_branches
        )
        default_branch_id = _optional_text(payload.get("default_branch_id"), label="install default branch")
        return cls(
            scope=scope,
            label=_required_text(payload, "label", label="install label"),
            default_port=default_port,
            default_branch_id=default_branch_id,
            branches=branches,
            fields=tuple(
                NodeAppInstallField.from_mapping(field) for field in raw_fields
            ),
            default_instance_key=(
                _optional_text(
                    payload.get("default_instance_key"),
                    label="install default instance key",
                )
                or DEFAULT_INSTANCE_KEY
            ),
            default_subfolder=(
                _optional_text(
                    payload.get("default_subfolder"), label="install default subfolder"
                )
                or ""
            ),
            profiles=(
                tuple(
                    NodeAppInstallProfile.from_mapping(profile)
                    for profile in _mapping_sequence(
                        payload["profiles"], label="install profiles"
                    )
                )
                if "profiles" in payload
                else STANDARD_INSTALL_PROFILES
            ),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "scope": self.scope,
            "label": self.label,
            "default_port": self.default_port,
            "default_branch_id": self.default_branch_id,
            "default_instance_key": self.default_instance_key,
            "default_subfolder": self.default_subfolder,
            "branches": [branch.to_mapping() for branch in self.branches],
            "fields": [field.to_mapping() for field in self.fields],
            "profiles": [profile.to_mapping() for profile in self.profiles],
        }


@dataclass(frozen=True, slots=True)
class NodeAppInstallCatalog:
    node: str
    recipes: tuple[NodeAppInstallRecipe, ...]

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallCatalog":
        return cls(
            node=_required_text(payload, "node", label="install catalog node"),
            recipes=tuple(
                NodeAppInstallRecipe.from_mapping(recipe)
                for recipe in _mapping_sequence(
                    payload.get("recipes"), label="install recipes"
                )
            ),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "node": self.node,
            "recipes": [recipe.to_mapping() for recipe in self.recipes],
        }


@dataclass(frozen=True, slots=True)
class NodeAppInstallStatus:
    job_id: str
    node: str
    scope: str
    state: NodeAppInstallState
    summary: str
    app_name: str | None = None
    detail: str | None = None
    progress_percent: float | None = None
    log_lines: tuple[str, ...] = ()
    started_at_unix_ms: int | None = None
    finished_at_unix_ms: int | None = None
    profile: AppInstallProfile = AppInstallProfile.STANDARD
    minecraft_loader: InstallableLoader | None = None

    def __post_init__(self) -> None:
        self.profile.validate_scope(self.scope)
        if self.minecraft_loader is not None:
            MinecraftLoader.validate_scope(self.scope)

    @property
    def running(self) -> bool:
        return self.state.running

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallStatus":
        raw_state = _required_text(payload, "state", label="install state")
        try:
            state = NodeAppInstallState(raw_state)
        except ValueError as xcp:
            raise ValueError("Install state is invalid.") from xcp
        progress_percent = _optional_progress(payload.get("progress_percent"))
        raw_log_lines = payload.get("log_lines", ())
        if not isinstance(raw_log_lines, Sequence) or isinstance(
            raw_log_lines, str | bytes
        ):
            raise ValueError("Install log lines are invalid.")
        log_lines: list[str] = []
        for line in raw_log_lines:
            if not isinstance(line, str):
                raise ValueError("Install log lines are invalid.")
            log_lines.append(line)
        return cls(
            job_id=_required_text(payload, "job_id", label="install job id"),
            node=_required_text(payload, "node", label="install node"),
            scope=_required_text(payload, "scope", label="install scope"),
            profile=AppInstallProfile(payload.get("profile", AppInstallProfile.STANDARD)),
            minecraft_loader=_OPTIONAL_LOADER.validate_python(payload.get("minecraft_loader")),
            state=state,
            summary=_required_text(payload, "summary", label="install summary"),
            app_name=_optional_text(payload.get("app_name"), label="install app name"),
            detail=_optional_text(payload.get("detail"), label="install detail"),
            progress_percent=progress_percent,
            log_lines=tuple(log_lines),
            started_at_unix_ms=_optional_timestamp(payload.get("started_at_unix_ms")),
            finished_at_unix_ms=_optional_timestamp(payload.get("finished_at_unix_ms")),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "node": self.node,
            "scope": self.scope,
            "profile": self.profile.value,
            "minecraft_loader": self.minecraft_loader.value if self.minecraft_loader is not None else None,
            "state": self.state.value,
            "summary": self.summary,
            "app_name": self.app_name,
            "detail": self.detail,
            "progress_percent": self.progress_percent,
            "log_lines": list(self.log_lines),
            "started_at_unix_ms": self.started_at_unix_ms,
            "finished_at_unix_ms": self.finished_at_unix_ms,
        }


@dataclass(frozen=True, slots=True)
class NodeAppInstallPreflight:
    """A non-secret validation result shown before an install starts."""

    node: str
    scope: str
    message: str

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "NodeAppInstallPreflight":
        return cls(
            node=_required_text(payload, "node", label="install preflight node"),
            scope=_required_text(payload, "scope", label="install preflight scope"),
            message=_required_text(
                payload, "message", label="install preflight message"
            ),
        )

    def to_mapping(self) -> dict[str, str]:
        return {
            "node": self.node,
            "scope": self.scope,
            "message": self.message,
        }


class InstallAvailability(BaseModel):
    """Locate the active or latest job without transferring installer logs."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    node: str = Field(min_length=1)
    job_id: str | None = Field(default=None, min_length=1)
    blocked: bool

    @model_validator(mode="after")
    def validate_active_job(self) -> InstallAvailability:
        if self.blocked and self.job_id is None:
            raise ValueError("A busy installer must identify its active job.")
        return self


class NodeCredentialSource(BaseModel):
    """Safe authentication metadata for one installed instance."""

    app_name: str = Field(min_length=1)
    label: str = Field(min_length=1)
    username: str | None = Field(default=None, min_length=1)
    credential_kinds: tuple[InstallCredentialKind, ...] = ()
    unavailable_reason: str | None = None

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True, hide_input_in_errors=True)

    @model_validator(mode="after")
    def _validate_availability(self) -> "NodeCredentialSource":
        if len(set(self.credential_kinds)) != len(self.credential_kinds):
            raise ValueError("Saved authentication types must be unique.")
        if self.credential_kinds:
            scopes = {CredentialScope.for_kind(kind) for kind in self.credential_kinds}
            if len(scopes) != 1 or self.unavailable_reason is not None:
                raise ValueError("Available authentication must belong to one game and have no failure reason.")
            if (CredentialScope.FACTORIO in scopes) != bool(self.username):
                raise ValueError("Only Factorio authentication requires a username.")
        elif self.username is not None or not self.unavailable_reason:
            raise ValueError("Unavailable authentication requires a reason and no username.")
        return self


class NodeCredentialSources(BaseModel):
    node: str = Field(min_length=1)
    sources: tuple[NodeCredentialSource, ...]

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True, hide_input_in_errors=True)

    @model_validator(mode="after")
    def _validate_sources(self) -> "NodeCredentialSources":
        names = {source.app_name.casefold() for source in self.sources}
        if len(names) != len(self.sources):
            raise ValueError("Saved authentication sources must be unique.")
        return self


class NodeAppInstallRequest(BaseModel):
    scope: str
    instance_key: str
    friendly_name: str
    subfolder: str
    port: InstallPort | None = None
    # Portal and nodes may be upgraded separately, so preserve the existing node wire key.
    branch_id: str = Field(
        validation_alias=AliasChoices("branch_id", "steam_branch_id"),
        serialization_alias="steam_branch_id",
    )
    public_listing: bool = Field(default=False, strict=True)
    minecraft: MinecraftInstallOptions | None = None
    inputs: dict[AppInstallInput, Annotated[str, StringConstraints(strip_whitespace=False)]] = Field(default_factory=dict, repr=False)
    profile: AppInstallProfile = AppInstallProfile.STANDARD
    archive_source: str | None = None

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)

    @model_validator(mode="after")
    def _validate_minecraft(self) -> "NodeAppInstallRequest":
        if self.scope.casefold() == "minecraft":
            require_minecraft_options(self.minecraft, self.port, self.branch_id)
        elif self.minecraft is not None:
            raise ValueError("Minecraft settings require the Minecraft scope.")
        return self

    @field_validator(
        "scope", "instance_key", "friendly_name", "subfolder", "branch_id"
    )
    @classmethod
    def _validate_required_text(cls, value: str, info: ValidationInfo) -> str:
        if not value:
            raise ValueError(f"{info.field_name} must not be empty")
        return value

    @field_validator("inputs", mode="before")
    @classmethod
    def _normalise_inputs(cls, raw: object) -> dict[AppInstallInput, str]:
        if raw is None:
            return {}
        if not isinstance(raw, Mapping):
            raise ValueError("inputs must be an object")
        inputs: dict[AppInstallInput, str] = {}
        for raw_key, raw_value in cast(Mapping[object, object], raw).items():
            try:
                input_key = AppInstallInput(raw_key)
            except (TypeError, ValueError) as xcp:
                raise ValueError("Install input is not supported.") from xcp
            if not isinstance(raw_value, str):
                raise ValueError(f"{input_key.value} must be text")
            value = input_key.normalise(raw_value)
            if value:
                inputs[input_key] = value
        return inputs


def _required_text(payload: Mapping[str, object], key: str, *, label: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label.title()} is invalid.")
    return value.strip()


def _optional_text(raw: object, *, label: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"{label.title()} is invalid.")
    text = raw.strip()
    return text or None


def _optional_positive_integer(raw: object, *, label: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ValueError(f"{label.title()} is invalid.")
    return raw


def _optional_progress(raw: object) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise ValueError("Install progress is invalid.")
    value = float(raw)
    if not 0.0 <= value <= 100.0:
        raise ValueError("Install progress is invalid.")
    return value


def _optional_timestamp(raw: object) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError("Install timestamp is invalid.")
    return raw


def _mapping_sequence(raw: object, *, label: str) -> tuple[Mapping[str, object], ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, str | bytes):
        raise ValueError(f"{label.title()} are invalid.")
    items: list[Mapping[str, object]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError(f"{label.title()} are invalid.")
        mapping = cast(Mapping[object, object], item)
        if any(not isinstance(key, str) for key in mapping):
            raise ValueError(f"{label.title()} are invalid.")
        items.append(cast(Mapping[str, object], mapping))
    return tuple(items)
