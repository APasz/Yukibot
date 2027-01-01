"""Game updates. Only UpdateProgress travels on the shared app streams."""

from dataclasses import dataclass, replace
from enum import StrEnum
from hashlib import sha256
from operator import is_none, not_
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, field_validator, model_validator

from apps._install_types import InstallableLoader, MinecraftHeapGiB, MinecraftJava, validate_java_versions


# The catalogue also supports explicit Refresh (true) and local-only progress reads (false).
type ReleaseRefresh = Literal["auto"] | bool


class AppUpdateProviderKind(StrEnum):
    STEAMCMD = "steamcmd"
    FACTORIO = "factorio"
    BEAMMP = "beammp"
    MINECRAFT = "minecraft"


class AppUpdateOperationKind(StrEnum):
    UPDATE = "update"
    VERIFY = "verify"

    @property
    def display_label(self) -> str:
        return "Verify / repair" if self is AppUpdateOperationKind.VERIFY else "Update"


class AppUpdateState(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class UpdateBranchConflict(RuntimeError):
    """The installation or available releases no longer match the operator's review."""


class UpdateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


type UpdateRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
UpdatePercent = Annotated[float, Field(ge=0, le=100)]


class AppUpdateTarget(UpdateModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    expected_branch_id: str = Field(min_length=1)
    update_branch_id: str = Field(min_length=1)
    revision: UpdateRevision
    confirm_downgrade: StrictBool = False
    custom_branch: StrictBool = False
    java_major: MinecraftJava | None = Field(default=None, exclude_if=is_none)
    beta_password: SecretStr | None = Field(default=None, min_length=1, max_length=256, repr=False, exclude=True)

    @field_validator("beta_password", mode="before")
    @classmethod
    def validate_steam_password(cls, value: object) -> SecretStr | None:
        """Reject invalid credentials before the model can trim leading or trailing characters."""
        if value is None:
            return None
        password = value.get_secret_value() if isinstance(value, SecretStr) else value
        if (
            not isinstance(password, str)
            or password != password.strip()
            or any(c in password for c in "\r\n\x00")
            or password.startswith(("+", "-"))
        ):
            raise ValueError("Invalid Steam beta password.")
        return SecretStr(password)

    def transport_payload(self) -> dict[str, object]:
        payload = self.model_dump(mode="json")
        if self.beta_password is not None:
            payload["beta_password"] = self.beta_password.get_secret_value()
        return payload


class UpdateCommand(AppUpdateTarget):
    action: AppUpdateOperationKind


@dataclass(frozen=True, slots=True)
class AppUpdateStatus:
    state: AppUpdateState
    summary: str
    operation_kind: AppUpdateOperationKind | None = None
    target_branch_id: str | None = None
    custom_branch: bool = False
    previous_version: str | None = None
    resulting_version: str | None = None
    progress_percent: UpdatePercent | None = None
    detail: str | None = None
    log_lines: tuple[str, ...] = ()
    started_at_unix_ms: int | None = None
    finished_at_unix_ms: int | None = None

    @property
    def running(self) -> bool:
        return self.state is AppUpdateState.RUNNING


class UpdateProgress(UpdateModel):
    label: str
    percent: UpdatePercent | None

    @classmethod
    def current(cls, status: AppUpdateStatus | None) -> "UpdateProgress | None":
        if status is None or not status.running:
            return None
        kind = status.operation_kind or AppUpdateOperationKind.UPDATE
        return cls(label=kind.display_label, percent=status.progress_percent)


class AppUpdateBranchState(UpdateModel):
    branch_id: str
    label: str
    version: str | None = None
    build_id: int | None = None
    password_required: bool = False
    password_saved: bool = False
    confirm_downgrade: bool = False
    opt_in: StrictBool = Field(default_factory=bool, exclude_if=not_)
    verify_blocked: str | None = None


class MinecraftUpdateDetails(UpdateModel):
    game_version: str
    loader: InstallableLoader
    max_heap_gib: MinecraftHeapGiB
    default_heap: StrictBool
    java_major: MinecraftJava | None = None
    java_versions: tuple[MinecraftJava, ...] = ()

    @model_validator(mode="after")
    def validate_choices(self) -> "MinecraftUpdateDetails":
        validate_java_versions(self.game_version, self.java_versions)
        return self


class AppUpdateInfo(UpdateModel):
    provider_kind: AppUpdateProviderKind
    provider_label: str
    selected_branch_id: str
    branches: tuple[AppUpdateBranchState, ...]
    installed_version: str | None = None
    minecraft: MinecraftUpdateDetails | None = Field(default=None, exclude_if=is_none)
    app_id: int | None = None
    installed_build_id: int | None = None
    installed_branch_id: str | None = None
    allows_custom_branch: bool = False
    custom_verify_available: bool = False
    recovery_required: bool = False

    @model_validator(mode="after")
    def validate_provider(self) -> "AppUpdateInfo":
        if (self.provider_kind is AppUpdateProviderKind.MINECRAFT) != (self.minecraft is not None):
            raise ValueError("Minecraft settings must match the update provider.")
        return self

    @property
    def revision(self) -> str:
        """Compute from this snapshot. Pydantic copies cached properties across model_copy updates."""
        # Include provider-specific release identities (e.g. the reviewed binary digest).
        return sha256(self.model_dump_json(serialize_as_any=True).encode()).hexdigest()


class UpdateCatalogue(UpdateModel):
    info: AppUpdateInfo
    revision: UpdateRevision
    checked_at_unix_ms: int | None
    blocked: str | None
    can_view_logs: bool
    attempt: AppUpdateStatus | None

    def without_logs(self) -> "UpdateCatalogue":
        # Steam's summary and failure detail can contain the same output as the log.
        status = self.attempt
        if status is not None:
            status = replace(status, summary=status.state.value.title(), detail=None, log_lines=())
        return self.model_copy(update={"can_view_logs": False, "attempt": status})


class UpdateStarted(UpdateModel):
    message: str
