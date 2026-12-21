"""Settings and console operations exposed by the node API."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Generator, Sequence
from contextlib import contextmanager
from functools import partial
from typing import Literal, Protocol, cast

from pydantic import ValidationError

from _async_utils import run_blocking, run_on_loop
from _security import LOG_ACCESS, Access_Control, Power_Level
from apps._setting_metadata import SettingValidationError
from apps._setting_models import SettingsEdit, StructuredSettings, StructuredSetting
from apps._app import App, AppStdoutTail
from apps._console import (
    ConsoleAction,
    ConsoleActionParameter,
    ConsoleActionResult,
    execute_console_action,
)
from apps._logs import LOG_PREVIEW_BYTES, InstanceLog, instance_logs
from apps._settings import (
    FloatSettingSpec, IntSettingSpec, Setting, Settings_Manager, SettingsConflictError, SettingsSnapshot, StringSettingSpec,
)
from apps.sevendays import SevenDays
from apps.sevendays.profiles import (
    ProfileInventory, ProfileMigrationExecution, ProfileMigrationPreview, ProfileMigrationRequest, ProfileMigrationResult,
)
from .console import (
    NodeConsoleActionEntry,
    NodeConsoleActionExecutionResult,
    NodeConsoleActionList,
    NodeConsoleActionParameter,
    NodeConsoleStdoutSnapshot,
)
from .settings import (
    NodeSettingChoice,
    NodeSettingEntry,
    NodeSettingForcedState,
    NodeSettingList,
    NodeSettingMutationResult,
    NodeSettingsActionResult,
)


class RuntimeHttpExceptionFactory(Protocol):
    """Builds a client-safe HTTP exception for a runtime operation failure."""

    def __call__(self, *, app: App, action: str, error: RuntimeError) -> Exception: ...


class NodeAppOperationsService:
    """Owns per-app settings and console business operations."""

    def __init__(
        self,
        *,
        node_name: Callable[[], str],
        require_acl: Callable[[], Access_Control],
        http_exception: Callable[[int, str | list[dict[str, object]]], Exception],
        runtime_http_exception: RuntimeHttpExceptionFactory,
        runtime_loop: Callable[[], asyncio.AbstractEventLoop | None],
        traffic_log: logging.Logger,
        invalidate_app_state: Callable[[str], None] | None = None,
    ) -> None:
        self._node_name = node_name
        self._require_acl = require_acl
        self._http_exception = http_exception
        self._runtime_http_exception = runtime_http_exception
        self._runtime_loop = runtime_loop
        self._traffic_log = traffic_log
        self._invalidate_app_state = invalidate_app_state

    async def _run_profile_operation[T](
        self, *, app: App, actor_user_id: int, operation: Callable[[SevenDays], Coroutine[object, object, T]],
    ) -> T:
        if not isinstance(app, SevenDays):
            raise self._http_exception(409, "Player profile migration is only available for 7 Days to Die.")
        level = max(app.save_file_write_level, app.config_file_write_level_for_root("platform"))
        await self._require_acl().perm_check(actor_user_id, level)
        try:
            return await run_on_loop(self._runtime_loop(), lambda: operation(app))
        except (ValueError, OSError) as error:
            raise self._http_exception(400, str(error)) from error
        except RuntimeError as error:
            raise self._http_exception(409, str(error)) from error

    async def player_profiles(self, *, app: App, actor_user_id: int) -> ProfileInventory:
        return await self._run_profile_operation(
            app=app, actor_user_id=actor_user_id, operation=lambda server: server.player_profiles(),
        )

    async def preview_player_profiles(
        self, *, app: App, actor_user_id: int, migration: ProfileMigrationRequest,
    ) -> ProfileMigrationPreview:
        return await self._run_profile_operation(
            app=app, actor_user_id=actor_user_id,
            operation=lambda server: server.preview_player_profile_migration(migration),
        )

    async def migrate_player_profiles(
        self, *, app: App, actor_user_id: int, execution: ProfileMigrationExecution,
    ) -> ProfileMigrationResult:
        result = await self._run_profile_operation(
            app=app, actor_user_id=actor_user_id, operation=lambda server: server.migrate_player_profiles(execution),
        )
        if self._invalidate_app_state is not None:
            self._invalidate_app_state(app.name)
        self._traffic_log.info(
            "Player profiles migrated: node=%s app=%s actor=%s profiles=%s saves=%s backup=%s",
            self._node_name(), app.name, actor_user_id, result.profile_count, result.save_count, result.backup_path,
        )
        return result

    def build_setting_list(self, *, app: App, actor_user_id: int) -> NodeSettingList:
        acl = self._require_acl()
        settings_manager = self.require_settings_manager(app)
        snapshot = settings_manager.snapshot(actor_user_id)
        entries = tuple(
            self._setting_entry(
                setting,
                acl=acl,
                actor_user_id=actor_user_id,
                settings_manager=settings_manager,
                snapshot=snapshot,
            )
            for setting in snapshot.page_options
        )
        editable_count = sum(entry.can_edit for entry in entries)
        structured = tuple(
            field.model_copy(update={
                "can_edit": acl.can(actor_user_id, Power_Level[field.permission_level]) and self._supported_field(field),
                "shape": field.shape if field.shape.applies else field.shape.model_copy(
                    update={"applies": settings_manager.app.default_hints.applies},
                ),
            })
            for field in snapshot.structured
        )
        return NodeSettingList(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            editable_count=editable_count,
            restricted_count=len(entries) - editable_count,
            has_pending_changes=bool(snapshot.pending_keys),
            pending_change_count=len(snapshot.pending_keys),
            required_save_level_name=snapshot.required_level.name,
            required_reload_level_name=snapshot.required_level.name,
            settings=entries,
            structured=StructuredSettings(version=1, fields=structured) if structured else None,
            conditions=settings_manager.app.conditions,
            revision=snapshot.revision,
        )

    @staticmethod
    def _supported_field(field: StructuredSetting) -> bool:
        if field.unavailable or not field.shape.supported:
            return False
        if field.renderer == "generic" and field.present:
            try:
                field.shape.validate_value(field.value, field.key, field.label, editing=False)
            except ValueError:
                return False
        return True

    async def _require_access(self, actor_user_id: int, level: Power_Level) -> None:
        try:
            await self._require_acl().perm_check(actor_user_id, level)
        except PermissionError as error:
            raise self._http_exception(403, str(error)) from error

    @contextmanager
    def _settings_errors(self, action: Literal["reload", "save"]) -> Generator[None]:
        try:
            yield
        except SettingsConflictError as error:
            raise self._http_exception(409, str(error)) from None
        except SettingValidationError as error:
            raise self._http_exception(400, [issue.model_dump(mode="json") for issue in error.issues]) from None
        except ValidationError:
            # Pydantic diagnostics can contain an entire configuration, including secrets.
            raise self._http_exception(400, "Invalid settings configuration.") from None
        except ValueError as error:
            raise self._http_exception(400, str(error)) from None
        except Exception:
            raise self._http_exception(500, f"Settings {action} failed.") from None

    async def edit_settings(
        self, *, app: App, actor_user_id: int, edit: SettingsEdit,
    ) -> NodeSettingList:
        manager = self.require_settings_manager(app)
        snapshot = manager.snapshot(actor_user_id)
        if snapshot.revision != edit.revision:
            raise self._http_exception(412, "Settings changed elsewhere. Load the latest settings before continuing.")
        settings = snapshot.page_options
        edits = [(item, edit.values[item.key].strip()) for item in settings if item.key in edit.values]
        if len(edits) != len(edit.values):
            raise self._http_exception(400, "Unknown or unavailable setting.")
        levels = [snapshot.required_level, *(item.power_level for item, _ in edits)]
        changes = edit.structured.changes if edit.structured else {}
        available = {field.key: field for field in snapshot.structured} if changes else {}
        for key in changes:
            field = available.get(key)
            if field is None:
                raise self._http_exception(400, "Unknown or unavailable structured setting.")
            levels.append(Power_Level[field.permission_level])
        await self._require_access(actor_user_id, max(levels))
        with self._settings_errors(edit.action):
            for key, change in changes.items():
                field = available[key]
                if not self._supported_field(field):
                    raise ValueError("Unknown or unavailable structured setting.")
                if change.op == "remove" and not field.shape.optional:
                    raise SettingValidationError.structured(key, f"{key} is required.")
                if change.op == "set" and change.value is None and not field.shape.nullable:
                    raise SettingValidationError.structured(key, f"{key} does not allow null.")
                if change.op == "set" and field.renderer == "generic":
                    field.shape.validate_value(change.value, field.key, field.label, editing=True)
            if edit.action == "reload":
                manager.load(actor_user_id)
            else:
                manager.save(actor_user_id, edits=edits, structured=changes, snapshot=snapshot)
        return self.build_setting_list(app=app, actor_user_id=actor_user_id)

    async def update_setting(
        self,
        *,
        app: App,
        setting_key: str,
        value: str,
        actor_user_id: int,
    ) -> NodeSettingMutationResult:
        setting = self.resolve_setting(app=app, setting_key=setting_key)
        await self._require_access(actor_user_id, setting.power_level)
        settings_manager = self.require_settings_manager(app)

        resolved_value = value.strip()
        try:
            settings_manager.update_setting(
                actor_user_id, setting, resolved_value, remember_input=True
            )
        except (IndexError, ValueError) as xcp:
            raise self._http_exception(400, str(xcp)) from xcp
        except Exception:
            raise self._http_exception(500, "Setting update failed.") from None

        self._traffic_log.info(
            "Node API setting updated: node=%s app=%s setting=%s actor=%s",
            self._node_name(),
            app.name,
            setting.key,
            actor_user_id,
        )
        snapshot = settings_manager.snapshot(actor_user_id)
        return NodeSettingMutationResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            setting_key=setting.key,
            message=setting.update_message(app.friendly, snapshot.value_for(setting)),
            setting=self._setting_entry(
                setting,
                acl=self._require_acl(),
                actor_user_id=actor_user_id,
                settings_manager=settings_manager,
                snapshot=snapshot,
            ),
        )

    async def save_settings(
        self, *, app: App, actor_user_id: int
    ) -> NodeSettingsActionResult:
        settings_manager = self.require_settings_manager(app)
        await self._require_access(actor_user_id, settings_manager.required_save_level(actor_user_id))
        with self._settings_errors("save"):
            settings_manager.save(actor_user_id)
        self._traffic_log.info(
            "Node API settings saved: node=%s app=%s actor=%s",
            self._node_name(),
            app.name,
            actor_user_id,
        )
        return NodeSettingsActionResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            message=f"Saved settings for {app.friendly}.",
        )

    async def reload_settings(
        self, *, app: App, actor_user_id: int
    ) -> NodeSettingsActionResult:
        settings_manager = self.require_settings_manager(app)
        await self._require_access(actor_user_id, settings_manager.required_reload_level(actor_user_id))
        with self._settings_errors("reload"):
            settings_manager.load(actor_user_id)
        self._traffic_log.info(
            "Node API settings reloaded: node=%s app=%s actor=%s",
            self._node_name(),
            app.name,
            actor_user_id,
        )
        return NodeSettingsActionResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            message=f"{app.friendly} settings reloaded from disk.",
        )

    async def list_logs(self, app: App, actor_user_id: int) -> tuple[InstanceLog, ...]:
        await self._require_access(actor_user_id, LOG_ACCESS)
        restricted = frozenset() if self._require_acl().can(actor_user_id, Power_Level.root) else app.cfg.logs.root_only
        return await run_blocking(instance_logs, app, restricted=restricted)

    def build_console_action_list(
        self, *, app: App, actor_user_id: int
    ) -> NodeConsoleActionList:
        acl = self._require_acl()
        runtime_running = app.check_running()
        return NodeConsoleActionList(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            actions=tuple(
                self._console_action_entry(
                    action=action,
                    actor_user_id=actor_user_id,
                    acl=acl,
                    runtime_running=runtime_running,
                )
                for action in app.console_actions
            ),
        )

    async def read_console_stdout(
        self,
        *,
        app: App,
        actor_user_id: int,
        max_lines: int = 200,
    ) -> NodeConsoleStdoutSnapshot:
        await self._require_acl().perm_check(actor_user_id, Power_Level.user)
        return await run_blocking(self.build_console_stdout_snapshot, app=app, max_lines=max_lines)

    def build_console_stdout_snapshot(
        self,
        *,
        app: App,
        max_lines: int = 200,
    ) -> NodeConsoleStdoutSnapshot:
        try:
            stdout_tail: AppStdoutTail = app.read_stdout_tail(max_lines=max_lines, max_bytes=LOG_PREVIEW_BYTES)
        except ValueError as xcp:
            raise self._http_exception(400, str(xcp)) from xcp
        except Exception as xcp:
            raise self._http_exception(
                500, f"Console stdout read failed: {xcp}"
            ) from xcp
        return NodeConsoleStdoutSnapshot(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            lines=stdout_tail.lines,
            truncated=stdout_tail.truncated,
            running=app.check_running(),
        )

    async def execute_console_action(
        self,
        *,
        app: App,
        action_key: str,
        raw_value: str | None,
        actor_user_id: int,
    ) -> NodeConsoleActionExecutionResult:
        action = self.resolve_console_action(app, action_key)
        await self._require_acl().perm_check(actor_user_id, action.power_level)
        try:
            loop = self._runtime_loop()
            result: ConsoleActionResult = await run_on_loop(
                loop,
                partial(
                    execute_console_action,
                    app=app,
                    is_running=app.check_running,
                    action=action,
                    raw_value=raw_value,
                    remember_input=False,
                ),
            )
        except ValueError as xcp:
            raise self._http_exception(400, str(xcp)) from xcp
        except RuntimeError as xcp:
            raise self._runtime_http_exception(
                app=app, action="Console action", error=xcp
            ) from xcp
        except Exception as xcp:
            raise self._http_exception(500, f"Console action failed: {xcp}") from xcp

        self._traffic_log.info(
            "Node API console action executed: node=%s app=%s action=%s actor=%s success=%s",
            self._node_name(),
            app.name,
            action.key,
            actor_user_id,
            result.success,
        )
        return NodeConsoleActionExecutionResult(
            app_name=app.name,
            app_friendly=app.friendly,
            node=self._node_name(),
            action_key=action.key,
            summary=result.summary,
            success=result.success,
            text=result.text,
            source=result.source,
        )

    def resolve_console_action(self, app: App, action_key: str) -> ConsoleAction:
        if not app.supports_console_actions:
            raise self._http_exception(
                404, f"{app.friendly} does not support console actions."
            )
        normalised_key = action_key.strip().casefold()
        if not normalised_key:
            raise self._http_exception(400, "Console action key must not be empty.")
        for action in app.console_actions:
            if action.key.casefold() == normalised_key:
                return action
        raise self._http_exception(404, f"Unknown console action: {action_key}")

    def _settings_for_app(self, app: App) -> tuple[Setting[object], ...]:
        settings_manager = self.require_settings_manager(app)
        return tuple(cast(Sequence[Setting[object]], settings_manager.app.settings_page_options))

    def resolve_setting(self, *, app: App, setting_key: str) -> Setting[object]:
        setting = self._setting_lookup(app).get(setting_key.casefold())
        if setting is None:
            raise self._http_exception(404, f"Unknown setting: {setting_key}")
        return setting

    def _setting_lookup(self, app: App) -> dict[str, Setting[object]]:
        return {
            setting.key.casefold(): setting for setting in self._settings_for_app(app)
        }

    def require_settings_manager(self, app: App) -> Settings_Manager:
        settings_manager = app.settings
        if settings_manager is None:
            raise self._http_exception(
                404, f"{app.friendly} does not support settings."
            )
        return settings_manager

    @staticmethod
    def _setting_value_text(
        setting: Setting[object],
        *,
        can_reveal: bool,
        snapshot: SettingsSnapshot,
    ) -> str:
        if setting.do_hide is None:
            return setting.spec.label_text(snapshot.value_for(setting))
        if setting.is_sensitive:
            return "REDACTED"
        if can_reveal:
            return "Hidden"
        return f"Hidden (requires {setting.do_hide.name.title()})"

    @classmethod
    def _setting_entry(
        cls,
        setting: Setting[object],
        *,
        acl: Access_Control,
        actor_user_id: int,
        settings_manager: Settings_Manager,
        snapshot: SettingsSnapshot,
    ) -> NodeSettingEntry:
        can_edit = acl.can(actor_user_id, setting.power_level)
        reveal_level = setting.do_hide
        can_reveal = reveal_level is not None and acl.can(actor_user_id, reveal_level)
        hidden = reveal_level is not None
        value = snapshot.value_for(setting)
        spec = setting.spec
        minimum = maximum = None
        if isinstance(spec, (IntSettingSpec, FloatSettingSpec)):
            minimum, maximum = spec.min_value, spec.max_value
            if isinstance(spec, IntSettingSpec) and not spec.allow_negative:
                minimum = max(0, minimum or 0)
        return NodeSettingEntry(
            key=setting.key,
            label=setting.label,
            type_name=setting.type_name,
            permission_level=setting.power_level.name.title(),
            permission_level_name=setting.power_level.name,
            default_text="" if hidden else spec.label_text(setting.default),
            description=setting.desc,
            paragraph=setting.paragraph,
            is_sensitive=setting.is_sensitive,
            value_text=cls._setting_value_text(
                setting,
                can_reveal=can_reveal,
                snapshot=snapshot,
            ),
            revealed_value_text=spec.label_text(value) if can_reveal else "",
            current_input_value="" if hidden else spec.input_text(value),
            has_pending_value=setting.key in snapshot.pending_keys,
            can_edit=can_edit,
            value_is_hidden=hidden,
            can_reveal_hidden_text=can_reveal,
            allows_text_input=not setting.strict_choice,
            allows_blank_input=setting.allows_blank_input,
            strict_choice=setting.strict_choice,
            choices=tuple(
                NodeSettingChoice(label=label, raw_value=raw_value)
                for label, raw_value in setting.choice_items()
            ),
            recent_inputs=setting.recent_inputs_for(actor_user_id) if can_edit else (),
            group_id=setting.group.name if setting.group is not None else None,
            group_label=setting.group.value if setting.group is not None else None,
            forced_states=cls._setting_forced_states(setting, settings_manager=settings_manager),
            swap_group=setting.swap_group,
            uses_slider=spec.slider,
            input_unit=spec.input_unit,
            # Decimal strings keep integer bounds lossless in the browser.
            min_value=str(minimum) if minimum is not None else None,
            max_value=str(maximum) if maximum is not None else None,
            hints=settings_manager.app.hints_for(spec),
            max_length=spec.max_length if isinstance(spec, StringSettingSpec) else None,
        )

    @staticmethod
    def _setting_forced_states(
        setting: Setting[object], *, settings_manager: Settings_Manager,
    ) -> tuple[NodeSettingForcedState, ...]:
        if setting.redact_value:
            return ()
        states: list[NodeSettingForcedState] = []
        for rule in setting.forced_state_rules:
            when_value = setting.spec.parse_input(setting.spec.serialise_value(rule.when_value))
            for forced_state in rule.forced_states:
                target = settings_manager.app.get_setting(forced_state.setting_key)
                if target is None or not target.show_in_settings or target.redact_value:
                    continue
                value = target.spec.parse_input(target.spec.serialise_value(forced_state.value))
                states.append(NodeSettingForcedState(
                    when_value=setting.spec.serialise_value(when_value), setting_key=target.key,
                    value=target.spec.serialise_value(value),
                ))
        return tuple(states)

    def _console_action_entry(
        self,
        *,
        action: ConsoleAction,
        actor_user_id: int,
        acl: Access_Control,
        runtime_running: bool,
    ) -> NodeConsoleActionEntry:
        parameter = action.parameter
        can_run = acl.can(actor_user_id, action.power_level)
        return NodeConsoleActionEntry(
            key=action.key,
            label=action.label,
            description=action.description,
            power_level_name=action.power_level.name,
            power_level_label=action.power_level.name.title(),
            requires_running=action.requires_running,
            can_run=can_run,
            runtime_running=runtime_running,
            hints=action.hints,
            parameter=self._console_action_parameter_entry(parameter) if parameter is not None else None,
        )

    @staticmethod
    def _console_action_parameter_entry(
        parameter: ConsoleActionParameter[object],
    ) -> NodeConsoleActionParameter:
        return NodeConsoleActionParameter(
            key=parameter.key,
            label=parameter.label,
            value_type_name=parameter.value_type_name,
            description=parameter.desc,
            max_length=parameter.max_length,
            multiline=parameter.multiline,
            strict_choice=parameter.strict_choice,
            allows_text_input=parameter.choice_spec is None
            or not parameter.strict_choice,
            choices=tuple(
                NodeSettingChoice(label=label, raw_value=raw_value)
                for label, raw_value in parameter.choice_items()
            ),
            # Keep the node wire field for older clients. Browser history is private to the viewer.
            recent_inputs=(),
        )
