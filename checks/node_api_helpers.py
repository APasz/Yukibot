"""Node API app and settings builders for temporary installations."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch

import hikari

import config
from _security import Power_Level
from apps._app import App
from apps._config import App_Config
from apps._mod import Mod, Mod_Manager
from apps._mod_catalog import LocalModSource, ModCatalog
from apps._platform import LINUX_X86_64
from apps._settings import (
    App_Settings,
    BoolSettingSpec,
    ChoiceSpec,
    IntSettingSpec,
    Setting,
    Settings_Manager,
    SettingSpec,
    StringSettingSpec,
)


class NodeAppStub(App[App_Config]):
    async def start(self) -> bool:
        return True

    async def stop(self) -> bool:
        return True


class _TestMod(Mod):
    async def install(self, src: Path, atomic: bool = True) -> None:
        del src, atomic


class SettingsAppStub(App_Settings):
    def __init__(self, pointer: Path, options: list[Setting[Any]]) -> None:
        self.saved = False
        self.loaded = False
        super().__init__(pointer, options)

    def _load(self) -> None:
        self.loaded = True
        for setting in self.options:
            if isinstance(setting.value, hikari.UndefinedType):
                setting.value = setting.default

    def save(self) -> None:
        self.saved = True


def _app_config(directory: Path | None = None, *, apps_dir: Path | None = None) -> App_Config:
    directory = directory or Path(".")
    return App_Config(
        name="minecraft_alpha",
        instance_key="alpha",
        friendly_name="Minecraft Alpha",
        directory=directory,
        apps_dir=apps_dir or directory,
        scope="minecraft",
    )


def _app_fixture[T: NodeAppStub](app_type: type[T], cfg: App_Config, *, running: bool) -> T:
    """Initialise the real base app without starting adapter services or writing to node logs."""
    app = object.__new__(app_type)
    with (
        TemporaryDirectory() as logs,
        patch.object(config, "DIR_LOG", Path(logs)),
        patch.object(app_type, "require_supported_platform", return_value=LINUX_X86_64),
    ):
        App.__init__(app, bot=Mock(), activity_manager=Mock(), cfg=cfg)
    app.check_running = Mock(return_value=running)
    return app


def _build_app(
    mod_manager: Mod_Manager | Mock | None,
    *,
    running: bool = False,
    app_type: type[NodeAppStub] = NodeAppStub,
    cfg: App_Config | None = None,
) -> NodeAppStub:
    if isinstance(mod_manager, Mock):
        if isinstance(mod_manager.list_mods.return_value, Mock):
            mod_manager.list_mods.return_value = ()
        if isinstance(mod_manager.mod_cls, Mock):
            mod_manager.mod_cls = _TestMod
    app = _app_fixture(app_type, cfg or _app_config(), running=running)
    if mod_manager is not None:
        app.mods = cast(Mod_Manager, mod_manager)
        app.mod_catalog = ModCatalog((LocalModSource(app.mods),))
    return app


def _attach_settings(app: NodeAppStub, settings_app: App_Settings) -> None:
    app.settings = Settings_Manager(app.cfg, settings_app)


def _setting(
    value_type: type[str] | type[bool] | type[int],
    label: str,
    key: str,
    *,
    value: str,
    choice_spec: ChoiceSpec | None = None,
    power_level: Power_Level = Power_Level.guest,
    is_sensitive: bool = False,
    do_hide: Power_Level | None = None,
) -> Setting[str] | Setting[bool] | Setting[int]:
    def build[T](spec: SettingSpec[T]) -> Setting[T]:
        setting = Setting(spec, label, key, (), default=spec.parse_input(value), power_level=power_level)
        setting.update(value)
        return setting

    if value_type is str:
        return build(StringSettingSpec(choice_spec, allow_blank=True, is_sensitive=is_sensitive, do_hide=do_hide))
    if value_type is bool:
        return build(BoolSettingSpec(choice_spec, do_hide=do_hide))
    if value_type is int:
        return build(IntSettingSpec(choice_spec, do_hide=do_hide))
    raise TypeError(f"Unsupported test setting value type: {value_type!r}")
