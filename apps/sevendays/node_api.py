"""7D2D sandbox snapshot transport, including the version-one node response."""

from __future__ import annotations

import logging
from typing import Self, TypeGuard

from pydantic import BaseModel, ConfigDict, StrictBool, field_validator, model_validator

from apps._app import App
from apps._sandbox_models import SevenDaysSandboxOptionsSnapshot
from apps.sevendays import SevenDays
from apps.sevendays.sandbox import SANDBOX_OPTIONS_PATH

log = logging.getLogger(__name__)
SANDBOX_OPTIONS_ROUTE = "/sevendays/sandbox-options"
SANDBOX_CODE_ROUTE = "/sevendays/sandbox-code"
_READ_ERROR = "The saved sandbox snapshot could not be read. Request a fresh snapshot from the running server."


def has_sandbox(app: App) -> TypeGuard[SevenDays]:
    return isinstance(app, SevenDays) and app.supports_sevendays_sandbox_options


class NodeSevenDaysSandboxOptionsState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    data_path: str = SANDBOX_OPTIONS_PATH.as_posix()
    file_exists: StrictBool
    payload: SevenDaysSandboxOptionsSnapshot | None = None
    load_error: str | None = None

    @field_validator("load_error")
    @classmethod
    def _safe_error(cls, value: str | None) -> str | None:
        # Older nodes include local paths and exception details.
        return _READ_ERROR if value is not None else None

    @model_validator(mode="after")
    def _check_result(self) -> Self:
        if self.payload is not None and self.load_error is not None:
            raise ValueError("A sandbox snapshot cannot have a load error.")
        if self.file_exists != (self.payload is not None or self.load_error is not None):
            raise ValueError("Inconsistent sandbox snapshot response.")
        return self

    @classmethod
    def read(cls, app: SevenDays) -> Self:
        try:
            snapshot = app.load_sandbox_options_snapshot()
        except FileNotFoundError:
            return cls(file_exists=False)
        except (ValueError, OSError):
            log.exception("Unable to read the 7D2D sandbox snapshot for %s", app.name)
            return cls(file_exists=True, load_error=_READ_ERROR)
        return cls(file_exists=True, payload=snapshot)
