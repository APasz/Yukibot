"""Explicit adapter exports; importing an adapter performs no global registration."""

import importlib
from dataclasses import dataclass
from typing import cast

from apps._app import App
from apps._config import App_Config
from apps._installation_models import AppInstanceTemplate


@dataclass(frozen=True, slots=True)
class AppRegistration[ConfigT: App_Config]:
    """An adapter's explicit type and built-in installation metadata."""

    app_type: type[App[ConfigT]]
    template: AppInstanceTemplate

    def __post_init__(self) -> None:
        if (
            not isinstance(self.app_type, type)
            or not issubclass(self.app_type, App)
            or self.app_type is App
        ):
            raise TypeError("App registrations must declare a concrete App subclass.")
        config_type: object = getattr(self.app_type, "cfg_cls", None)
        if not isinstance(config_type, type) or not issubclass(config_type, App_Config):
            raise TypeError(
                f"{self.app_type.__name__}.cfg_cls must be an App_Config subclass"
            )
        if not isinstance(self.template, AppInstanceTemplate):
            raise TypeError("App registrations must declare an AppInstanceTemplate.")


def validate_scope_name(raw: str) -> str:
    scope = raw.strip()
    if not scope:
        raise ValueError("Scope must not be empty.")
    if not scope.isidentifier() or scope.startswith("_"):
        raise ValueError("Scope must be a public app module name.")
    return scope


def load_app_registration(scope: str) -> AppRegistration[App_Config]:
    """Load the adapter explicitly exported by a scope, never an imported base class."""

    scope = validate_scope_name(scope)
    module = importlib.import_module(f"apps.{scope}")
    registration: object = getattr(module, "APP_REGISTRATION", None)
    if not isinstance(registration, AppRegistration):
        raise TypeError(
            f"apps.{scope} must export an AppRegistration as APP_REGISTRATION"
        )
    return cast(AppRegistration[App_Config], registration)


def load_app_types(scope: str) -> tuple[type[App[App_Config]], type[App_Config]]:
    app_type = load_app_registration(scope).app_type
    return app_type, cast(type[App_Config], getattr(app_type, "cfg_cls"))
