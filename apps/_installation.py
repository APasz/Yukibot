"""Instance creation and installation planning with explicit adapter dependencies."""

import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Final

import config
from apps._install_types import (
    FACTORIO_DEFAULT_SAVE_FILE, DEFAULT_INSTANCE_KEY as DEFAULT_INSTANCE_KEY, minecraft_java, optional_install_port,
)
from apps._app import App
from apps._config import (
    App_Config,
    SteamUpdateBranch,
    SteamUpdateConfig,
    normalise_optional_text,
    resolve_config_path,
    validate_required_friendly_name as validate_required_friendly_name,
)
from apps._installation_models import (
    AppInstallInput,
    AppInstanceCreateRequest,
    AppInstanceCreationPlan,
    AppInstanceInstallDefaults,
    AppInstanceTemplate,
    AppInstallRecipe,
    AppNativeInstallRecipe,
    AppFactorioInstallRecipe,
    AppSteamInstallRecipe,
)
from apps._instances import AppInstanceStore, as_json_mapping, read_json_object
from apps._registry import load_app_registration, validate_scope_name
from apps._steam import (
    cached_steam_update_branches,
    merge_steam_update_branches,
    steam_update_preset_for_scope,
)

log = logging.getLogger(__name__)

type ManagedAppType = type[App[App_Config]]

_DEFAULT_INSTANCE_KEY_SEQUENCE: Final[tuple[str, ...]] = (
    DEFAULT_INSTANCE_KEY,
    "beta",
    "charlie",
    "delta",
    "echo",
    "foxtrot",
    "golf",
    "hotel",
    "india",
    "juliett",
    "kilo",
    "lima",
    "mike",
    "november",
    "oscar",
    "papa",
    "quebec",
    "romeo",
    "sierra",
    "tango",
    "uniform",
    "victor",
    "whiskey",
    "x-ray",
    "yankee",
    "zulu",
)


def next_available_instance_key(existing_instance_keys: Iterable[str]) -> str:
    """Return the next conventional key after the configured instance count."""

    existing_keys = tuple(existing_instance_keys)
    occupied_keys = {instance_key.casefold() for instance_key in existing_keys}
    sequence_index = len(existing_keys)
    while True:
        cycle, word_index = divmod(sequence_index, len(_DEFAULT_INSTANCE_KEY_SEQUENCE))
        instance_key = _DEFAULT_INSTANCE_KEY_SEQUENCE[word_index]
        candidate = instance_key if cycle == 0 else f"{instance_key}-{cycle + 1}"
        if candidate not in occupied_keys:
            return candidate
        sequence_index += 1


def validate_instance_key(raw: str) -> str:
    instance_key = raw.strip()
    if not instance_key:
        raise ValueError("Instance key must not be empty.")
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
    if any(char not in allowed for char in instance_key):
        raise ValueError("Instance key may only use letters, numbers, `_`, and `-`.")
    return instance_key


def _resolve_install_directory(raw: str) -> tuple[Path, Path]:
    """Return the relative folder and the exact destination checked against DIR_APP."""
    subfolder = Path(raw.strip())
    if subfolder.is_absolute():
        raise ValueError("Subfolder must be relative to DIR_APP.")

    parts = subfolder.parts
    if not parts:
        raise ValueError("Subfolder must not be empty.")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Subfolder must stay within DIR_APP.")

    # Registration stores the subfolder in a tokenised configuration path.
    if resolve_config_path(subfolder.as_posix(), directory=None) != subfolder:
        raise ValueError("The install folder cannot contain configuration tokens.")
    resolved_path = (config.APP_PATH / subfolder).resolve()
    app_root = config.APP_PATH.resolve()
    if resolved_path == app_root:
        raise ValueError("Subfolder must name a directory beneath DIR_APP.")
    try:
        resolved_path.relative_to(app_root)
    except ValueError as xcp:
        raise ValueError("Subfolder must stay within DIR_APP.") from xcp
    return subfolder, resolved_path


def instance_template_for_scope(scope: str) -> AppInstanceTemplate | None:
    try:
        return load_app_registration(scope).template
    except ModuleNotFoundError as error:
        if error.name == f"apps.{scope}":
            return None
        raise


def _scope_paths() -> Iterable[Path]:
    return (
        entry
        for entry in Path("apps").iterdir()
        if entry.is_dir()
        and not entry.name.startswith("_")
        and (entry / "__init__.py").is_file()
    )


class AppInstanceInstaller:
    """Plan and register new instances using adapter-owned installation contracts."""

    def __init__(
        self,
        *,
        load_scope_types: Callable[[str], tuple[ManagedAppType, type[App_Config]]],
        validate_directory: Callable[[Path], None] | None = None,
    ) -> None:
        self.load_scope_types = load_scope_types
        self._validate_directory = validate_directory

    def list_create_scopes(self) -> tuple[str, ...]:
        scopes = (
            entry.name for entry in _scope_paths() if self._scope_supports_create(entry)
        )
        return tuple(sorted(scopes, key=str.casefold))

    def suggest_instance_install_defaults(
        self, *, scope: str
    ) -> AppInstanceInstallDefaults:
        """Suggest an unused instance ID and install folder for one app scope."""

        scope_key = validate_scope_name(scope).casefold()
        scope_path = Path("apps") / scope_key
        if not scope_path.is_dir():
            raise ValueError(f"Unknown app scope: {scope_key}")
        app_cls, _ = self.load_scope_types(scope_key)
        app_cls.require_supported_platform()
        existing_instance_keys = tuple(read_json_object(scope_path / "instances.json"))
        instance_key = next_available_instance_key(existing_instance_keys)
        template = instance_template_for_scope(scope_key)
        subfolder = (
            template.first_install_subfolder
            if template is not None
            and template.first_install_subfolder is not None
            and not existing_instance_keys
            else f"{scope_key}-{instance_key}"
        )
        return AppInstanceInstallDefaults(
            instance_key=instance_key, subfolder=subfolder
        )

    def list_install_recipes(self) -> tuple[AppInstallRecipe, ...]:
        """Return the node's native installation recipes."""

        recipes = [
            recipe
            for entry in _scope_paths()
            if (recipe := self._install_recipe_for_scope(entry.name)) is not None
        ]
        return tuple(sorted(recipes, key=lambda recipe: recipe.label.casefold()))

    def prepare_instance_creation(
        self, request: AppInstanceCreateRequest
    ) -> AppInstanceCreationPlan:
        """Validate a new instance before files are provisioned for it."""

        plan, _, _ = self._prepare_instance_creation(request)
        return plan

    def _prepare_instance_creation(
        self, request: AppInstanceCreateRequest
    ) -> tuple[AppInstanceCreationPlan, str, Mapping[str, object]]:
        """Resolve the plan and its template from the same instance metadata."""

        scope = validate_scope_name(request.scope)
        instance_key = validate_instance_key(request.instance_key)
        friendly_name = validate_required_friendly_name(request.friendly_name)
        subfolder, directory = _resolve_install_directory(request.subfolder)
        if request.planned_directory is not None and request.planned_directory != directory:
            raise ValueError("The install folder changed during installation.")
        if self._validate_directory is not None:
            self._validate_directory(directory)
        scope_path = Path("apps") / scope
        if not scope_path.is_dir():
            raise ValueError(f"Unknown app scope: {scope}")
        app_cls, _ = self.load_scope_types(scope)
        app_cls.require_supported_platform()
        template = instance_template_for_scope(scope)
        join_port = request.port
        if template is not None:
            template.validate_request(request)
            if join_port is None:
                join_port = template.join_port
        server_log_file = normalise_optional_text(request.server_log_file)
        admin_password = None
        if (
            template is not None
            and AppInstallInput.ADMIN_PASSWORD in template.install_inputs
        ):
            admin_password = normalise_optional_text(request.admin_password)

        instances_path = scope_path / "instances.json"
        raw = read_json_object(instances_path)
        AppInstanceStore(instances_path).require_available_key(
            instance_key, payload=raw
        )
        source = self._find_instance_template(raw, builtin=template)
        if source is not None:
            template_key, template_payload = source
        elif template is not None:
            template_key, template_payload = "default", template.to_payload()
        else:
            raise ValueError(
                f"Scope `{scope}` does not contain a usable instance template. "
                f"Add `{instances_path}` with a template entry first."
            )

        steam_branch = self._validate_steam_install_branch(
            scope=scope, branch_id=request.steam_branch
        )
        plan = AppInstanceCreationPlan(
            scope=scope,
            instance_key=instance_key,
            friendly_name=friendly_name,
            subfolder=subfolder,
            directory=directory,
            join_port=optional_install_port(join_port),
            server_log_file=server_log_file,
            admin_password=admin_password,
            steam_branch=steam_branch,
            scope_path=scope_path,
            instances_path=instances_path,
        )
        return plan, template_key, template_payload

    def create_instance(self, request: AppInstanceCreateRequest) -> str:
        plan, template_key, template_payload = self._prepare_instance_creation(request)
        next_payload = dict(template_payload)
        for field_name in ("name", "scope", "instance_key", "apps_dir"):
            next_payload.pop(field_name, None)
        next_payload["friendly_name"] = plan.friendly_name
        next_payload["directory"] = f"{{APPS}}/{plan.subfolder.as_posix()}"
        if plan.join_port is not None:
            next_payload.pop("port", None)
            next_payload["join_port"] = plan.join_port
        if plan.server_log_file is not None:
            next_payload["server_log_file"] = plan.server_log_file
        if plan.admin_password is not None:
            next_payload["admin_password"] = plan.admin_password
        if request.clear_template_version:
            next_payload.pop("version", None)
        elif request.initial_version is not None:
            next_payload["version"] = request.initial_version.model_dump(
                mode="json", exclude_none=True
            )
        if plan.steam_branch is not None:
            steam_recipe = self._install_recipe_for_scope(plan.scope)
            if not isinstance(steam_recipe, AppSteamInstallRecipe):
                raise ValueError(
                    f"SteamCMD installation is not supported for scope `{plan.scope}`."
                )
            selected_steam_update = steam_recipe.steam_update.with_selected_branch(
                plan.steam_branch,
                add_if_missing=True,
            )
            next_payload["steam_update"] = selected_steam_update.model_dump(
                mode="json", exclude_none=True
            )
        if request.minecraft is not None:
            next_payload["managed_install"] = True
            next_payload["max_heap_gib"] = request.minecraft.max_heap_gib
            if request.initial_version is None:
                raise ValueError("A Minecraft installation requires a game version.")
            next_payload["java_major"] = minecraft_java(request.initial_version.semantic_main, request.minecraft.java_major)
        if request.factorio_update is not None:
            next_payload["factorio_update"] = request.factorio_update.model_dump(mode="json", exclude_none=True)
            next_payload["factorio_save_file"] = FACTORIO_DEFAULT_SAVE_FILE
            next_payload["factorio_create_fresh_world"] = True
            next_payload.pop("factorio_fresh_save_file", None)

        AppInstanceStore(plan.instances_path).add(plan.instance_key, next_payload)
        instance_name = f"{plan.scope}_{plan.instance_key}"
        log.info(
            f"Created app instance `{instance_name}` from template `{plan.scope}:{template_key}`"
        )
        return instance_name

    @staticmethod
    def _find_instance_template(
        payload: Mapping[str, object],
        *,
        builtin: AppInstanceTemplate | None = None,
    ) -> tuple[str, Mapping[str, object]] | None:
        if builtin is not None and not builtin.inherit_instance_settings:
            return None
        for instance_key, value in payload.items():
            template_payload = as_json_mapping(value)
            if template_payload is not None:
                return (str(instance_key), template_payload)
        return None

    def _scope_supports_create(self, scope_path: Path) -> bool:
        app_cls, _ = self.load_scope_types(scope_path.name)
        if app_cls.platform_support_error() is not None:
            return False
        instances_path = scope_path / "instances.json"
        raw = read_json_object(instances_path)
        return (
            self._find_instance_template(raw) is not None
            or instance_template_for_scope(scope_path.name) is not None
        )

    def _install_recipe_for_scope(
        self, scope: str
    ) -> AppInstallRecipe | None:
        scope_key = scope.strip().casefold()
        scope_path = Path("apps") / scope_key
        if not scope_path.is_dir() or not (scope_path / "__init__.py").is_file():
            return None
        app_cls, _ = self.load_scope_types(scope_key)
        if app_cls.platform_support_error() is not None:
            return None
        template = instance_template_for_scope(scope_key)
        if template is None:
            return None
        if template.native_releases is not None:
            return AppNativeInstallRecipe(
                scope=scope_key, label=template.label or scope_key.title(), default_port=template.join_port,
                inputs=template.install_inputs, discover=template.native_releases,
            )
        if template.factorio_update is not None:
            return AppFactorioInstallRecipe(
                scope=scope_key,
                label=template.label or scope_key.title(),
                default_port=template.join_port,
                inputs=template.install_inputs,
                factorio_update=template.factorio_update,
            )
        steam_update = template.resolved_steam_update()
        if steam_update is None:
            return None
        configured_template = self._find_instance_template(
            read_json_object(scope_path / "instances.json"), builtin=template
        )
        template_payload: Mapping[str, object] = {} if configured_template is None else configured_template[1]
        return AppSteamInstallRecipe(
            scope=scope_key,
            label=template.label or scope_key.replace("_", " ").title(),
            default_port=template.join_port,
            steam_update=self._steam_install_config_from_template(
                scope=scope_key,
                default_config=steam_update,
                template_payload=template_payload,
            ),
            inputs=template.install_inputs,
            game_server_login_token_app_id=template.game_server_login_token_app_id,
            post_steam_install=template.post_steam_install,
        )

    @staticmethod
    def _steam_install_config_from_template(
        *,
        scope: str,
        default_config: SteamUpdateConfig,
        template_payload: Mapping[str, object],
    ) -> SteamUpdateConfig:
        configured_payload = template_payload.get("steam_update")
        if configured_payload is None:
            configured_config = default_config.model_copy(deep=True)
        else:
            if not isinstance(configured_payload, Mapping):
                raise ValueError(
                    f"Steam update configuration for scope `{scope}` must be an object."
                )
            configured_config = SteamUpdateConfig.model_validate(configured_payload)
            if configured_config.app_id != default_config.app_id:
                raise ValueError(
                    f"Steam app ID for scope `{scope}` does not match its installation recipe."
                )
        discovered_branches = (
            cached_steam_update_branches(default_config.app_id, allow_stale=True) or ()
        )
        merged_config = configured_config.model_copy(
            update={
                "branches": merge_steam_update_branches(
                    discovered_branches, configured_config.branches
                )
            }
        )
        preset = steam_update_preset_for_scope(scope)
        return (
            merged_config if preset is None else preset.normalise_config(merged_config)
        )

    def _validate_steam_install_branch(
        self, *, scope: str, branch_id: str | None
    ) -> str | None:
        preset = steam_update_preset_for_scope(scope)
        if branch_id is None:
            if preset is not None and preset.required_selected_branch is not None:
                return preset.required_selected_branch
            return None
        recipe = self._install_recipe_for_scope(scope)
        if not isinstance(recipe, AppSteamInstallRecipe):
            raise ValueError(
                f"SteamCMD installation is not supported for scope `{scope}`."
            )
        requested_branch = SteamUpdateBranch(
            branch_id=preset.validate_selected_branch(branch_id)
            if preset is not None
            else branch_id
        )
        try:
            return recipe.steam_update.branch(requested_branch.branch_id).branch_id
        except ValueError:
            return requested_branch.branch_id
