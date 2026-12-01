import sys
from pathlib import Path
from types import ModuleType
from typing import cast
from unittest.mock import Mock

import pytest

import config
from apps._app import App
from apps._config import App_Config, SteamUpdatePreset
from apps._installation import AppInstanceInstaller
from apps._installation_models import (
    AppInstallInput,
    AppInstanceCreateRequest,
    AppInstanceTemplate,
)
from apps._instances import AppInstanceStore, read_json_object
from apps._registry import AppRegistration, load_app_registration, load_app_types
from apps.ats import ATS
from apps.beammp import BeamMP
from apps.ets import ETS
from apps.factorio import Factorio
from apps.gmod import Gmod
from apps.minecraft import Minecraft, Minecraft_Config
from apps.satisfactory import Satisfactory, Satisfactory_Config
from apps.sevendays import SevenDays


class _ImportedAdapter(App[App_Config]):
    pass


class _CustomAdapter(App[App_Config]):
    pass


@pytest.mark.parametrize(
    ("scope", "adapter", "config_type"),
    (
        ("ats", ATS, App_Config),
        ("beammp", BeamMP, App_Config),
        ("ets", ETS, App_Config),
        ("factorio", Factorio, App_Config),
        ("gmod", Gmod, App_Config),
        ("minecraft", Minecraft, Minecraft_Config),
        ("satisfactory", Satisfactory, Satisfactory_Config),
        ("sevendays", SevenDays, App_Config),
    ),
)
def test_builtin_adapters_are_explicitly_registered(
    scope: str,
    adapter: type[App[App_Config]],
    config_type: type[App_Config],
) -> None:
    assert load_app_types(scope) == (adapter, config_type)


@pytest.fixture
def custom_module(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = ModuleType("apps.custom")
    monkeypatch.setattr(module, "ImportedAdapter", _ImportedAdapter, raising=False)
    monkeypatch.setattr(module, "CustomAdapter", _CustomAdapter, raising=False)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def test_imported_adapter_cannot_override_explicit_registration(
    custom_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registration = AppRegistration(
        app_type=_CustomAdapter, template=AppInstanceTemplate()
    )
    monkeypatch.setattr(custom_module, "APP_REGISTRATION", registration, raising=False)
    assert load_app_registration("custom") is registration
    assert load_app_types("custom") == (_CustomAdapter, App_Config)


def test_missing_registration_fails_without_guessing(custom_module: ModuleType) -> None:
    with pytest.raises(TypeError, match="APP_REGISTRATION"):
        load_app_registration("custom")


@pytest.mark.parametrize(
    "scope", ("../custom", "custom.child", "_app", "custom-name", "")
)
def test_registry_rejects_invalid_module_names(scope: str) -> None:
    with pytest.raises(ValueError, match="Scope must"):
        load_app_registration(scope)


def test_new_adapter_supplies_its_own_installation_without_central_configuration(
    custom_module: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope_path = tmp_path / "apps" / "custom"
    scope_path.mkdir(parents=True)
    (scope_path / "__init__.py").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "APP_PATH", tmp_path / "games")
    preset = SteamUpdatePreset(app_id=12345)
    build_config = Mock(wraps=preset.build_config)
    monkeypatch.setattr(custom_module, "STEAM_UPDATE_PRESET", preset, raising=False)
    registration = AppRegistration(
        app_type=_CustomAdapter,
        template=AppInstanceTemplate(
            label="Custom Game",
            join_port=12345,
            first_install_subfolder="custom-server",
            steam_update_factory=build_config,
        ),
    )
    monkeypatch.setattr(custom_module, "APP_REGISTRATION", registration, raising=False)
    installer = AppInstanceInstaller(load_scope_types=load_app_types)

    assert installer.list_create_scopes() == ("custom",)
    assert (
        installer.suggest_instance_install_defaults(scope="custom").subfolder
        == "custom-server"
    )
    build_config.assert_not_called()
    read = Mock(wraps=read_json_object)
    with monkeypatch.context() as catalog_check:
        catalog_check.setattr("apps._installation.read_json_object", read)
        (recipe,) = installer.list_steam_install_recipes()
    read.assert_called_once_with(Path("apps/custom/instances.json"))
    build_config.assert_called_once_with()
    assert recipe.scope == "custom" and recipe.steam_update.app_id == 12345
    unrelated_scope = tmp_path / "apps" / "broken"
    unrelated_scope.mkdir()
    (unrelated_scope / "__init__.py").touch()
    (unrelated_scope / "instances.json").write_text("{invalid")
    assert (
        installer.create_instance(
            AppInstanceCreateRequest(
                scope="custom",
                instance_key="alpha",
                friendly_name="Custom Alpha",
                subfolder="custom-server",
                steam_branch="public",
            )
        )
        == "custom_alpha"
    )
    payload = AppInstanceStore(scope_path / "instances.json").instance("alpha")
    assert payload["join_port"] == 12345
    assert isinstance(payload["steam_update"], dict)
    assert payload["steam_update"]["app_id"] == 12345


def test_installation_requests_hide_secret_fields() -> None:
    request = AppInstanceCreateRequest(
        scope="custom",
        instance_key="alpha",
        friendly_name="Custom",
        subfolder="custom",
        admin_password="private-password",
        steam_game_server_login_token="private-token",
    )
    assert "private-password" not in repr(request)
    assert "private-token" not in repr(request)


@pytest.mark.parametrize("value", (None, {}, object()))
def test_invalid_steam_factory_results_fail_explicitly(value: object) -> None:
    template = AppInstanceTemplate(steam_update_factory=Mock(return_value=value))
    with pytest.raises(TypeError, match="SteamUpdateConfig"):
        template.resolved_steam_update()


@pytest.mark.parametrize(
    "inputs",
    (
        ("admin_password",),
        (AppInstallInput.ADMIN_PASSWORD, AppInstallInput.ADMIN_PASSWORD),
    ),
)
def test_invalid_installation_input_declarations_are_rejected(
    inputs: tuple[object, ...],
) -> None:
    with pytest.raises((TypeError, ValueError), match="[Ii]nputs"):
        AppInstanceTemplate(install_inputs=cast(tuple[AppInstallInput, ...], inputs))
