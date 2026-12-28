"""Managed app doubles for lifecycle and chat relay checks."""

from __future__ import annotations

from pathlib import Path

from _discord import App_Bound
from apps._app import AM_Receiver, App, AppPortClaim
from apps._config import (
    App_Config,
    AppVersion,
    normalise_app_version,
)
from apps._platform import AppPlatform


class _DummyReceiver(AM_Receiver):
    async def send(self, payload: App_Bound) -> None:
        return None


class RecordingReceiver(AM_Receiver):
    def __init__(self) -> None:
        self.payloads: list[App_Bound] = []

    async def send(self, payload: App_Bound) -> None:
        self.payloads.append(payload)


class ManagedAppStub(App[App_Config]):
    supported_platforms = frozenset({AppPlatform.current()})

    _test_port_claims: tuple[AppPortClaim, ...] = ()

    @property
    def listening_port_claims(self) -> tuple[AppPortClaim, ...]:
        return self._test_port_claims

    async def start(self) -> bool:
        return True

    async def stop(self) -> bool:
        return True


def managed_app[T: App](app_type: type[T], cfg: App_Config) -> T:
    """Initialise a partial app without starting game adapters or writing logs."""
    app = object.__new__(app_type)
    app.name = cfg.name
    app.friendly = cfg.friendly_name or cfg.name
    app.scope = cfg.scope
    app.directory = cfg.directory
    object.__setattr__(app, "cfg", cfg)
    app.file_instances = cfg.apps_dir / "instances.json"
    return app


def _build_dummy_app(
    *,
    root: Path | None = None,
    enabled: bool = True,
    chat_relay_outbound: bool = False,
    has_receiver: bool = False,
    join_host: str = "play.example.com",
    join_port: int | None = None,
    version: str | AppVersion | None = None,
) -> ManagedAppStub:
    resolved_version = normalise_app_version(version)
    cfg = App_Config(
        name="dummy" if root is None else "dummy_alpha",
        instance_key="alpha",
        friendly_name="Dummy",
        directory=Path(".") if root is None else root / "dummy",
        apps_dir=Path(".") if root is None else root,
        enabled=enabled,
        scope="dummy",
        join_host=join_host,
        join_port=join_port,
        version=resolved_version,
    )
    app = managed_app(ManagedAppStub, cfg)
    app.chat_relay_outbound = chat_relay_outbound
    app.am_receiver = _DummyReceiver() if has_receiver else None
    return app
