"""Settings and console operations exposed by the node API."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from functools import partial
from typing import Literal, Protocol

from pydantic import ValidationError

from _async_utils import run_blocking, run_on_loop
from _audit import audit_log
from _file import atomic_write_files
from _security import LOG_ACCESS, Access_Control, Power_Level
from apps._player_access import PLAYER_ACCESS_KEY, AccessPlayer, PlayerAccessEdit, PlayerAccessResult, PlayerLookup
from apps._sandbox_models import SandboxCodeEdit, SandboxCodeSettings
from apps._setting_metadata import SettingValidationError
from apps._setting_models import (
    RevealedSetting, SettingCondition, SettingReferencePage, SettingReferenceQuery, SettingReveal, SettingsEdit,
    StructuredSetting, StructuredSettings, supports_edit,
)
from apps._app import App
from apps._config import App_Config
from apps._console import (
    ConsoleAction,
    ConsoleActionParameter,
    ConsoleActionResult,
    execute_console_action,
)
from apps._logs import LOG_PREVIEW_BYTES, InstanceLog, LogSource, instance_logs
from apps._settings import (
    DraftState, FloatSettingSpec, IntSettingSpec, PrivacyKind, Setting, Settings_Manager, SettingsConflictError,
    SettingsSnapshot, StringSettingSpec,
)
from apps.minecraft import Minecraft, Minecraft_Settings
from apps.minecraft.player_access import PlayerAccessPlan, access_field as minecraft_access, lookup_player
from apps.sevendays import SevenDays, SevenDays_Settings
from apps.sevendays.player_access import SevenDaysAccessPlan, access_field as sevendays_access
from apps.sevendays.sandbox import SANDBOX_CODE_KEY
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
    HIDDEN_MASK,
    RESTRICTED_MASKS,
    SECRET_MASK,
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
        instance_maintenance: Callable[[App], AbstractContextManager[None]] | None = None,
    ) -> None:
        self._node_name = node_name
        self._require_acl = require_acl
        self._http_exception = http_exception
        self._runtime_http_exception = runtime_http_exception
        self._runtime_loop = runtime_loop
        self._traffic_log = traffic_log
        self._invalidate_app_state = invalidate_app_state
        self._instance_maintenance = instance_maintenance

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

    @contextmanager
    def _settings_conflicts(self) -> Generator[None]:
        try:
            yield
        except SettingsConflictError as error:
            raise self._http_exception(409, str(error)) from None

    async def _settings_snapshot(
        self, manager: Settings_Manager, actor: int, revision: str | None = None,
    ) -> SettingsSnapshot:
        with self._settings_conflicts():
            snapshot = await run_blocking(manager.snapshot, actor)
        if revision is not None:
            self._check_settings_revision(snapshot, revision)
        return snapshot

    def _check_settings_revision(self, snapshot: SettingsSnapshot, revision: str) -> None:
        if revision != snapshot.revision:
            raise self._http_exception(412, "Settings changed elsewhere. Load the latest settings before continuing.")

    async def sandbox_code(
        self, app: SevenDays, actor: int, edit: SandboxCodeEdit | None = None,
    ) -> SandboxCodeSettings:
        if edit is None:
            snapshot = await self._settings_snapshot(self.require_settings_manager(app), actor)
        else:
            snapshot = await self.save_single_setting(
                app, actor, SANDBOX_CODE_KEY, edit.code, revision=edit.revision, return_snapshot=True,
            )
            assert snapshot is not None
        setting = next((item for item in snapshot.options if item.key == SANDBOX_CODE_KEY), None)
        code = snapshot.loaded_value_for(setting) if setting is not None else None
        if setting is None or setting.redact_value or not isinstance(code, str):
            raise self._http_exception(409, "Sandbox Code is unavailable. Reload Settings and try again.")
        return SandboxCodeSettings(
            code=code,
            revision=snapshot.revision,
            can_edit=self._require_acl().can(actor, setting.power_level),
            settings_pending=bool(snapshot.pending_keys),
        )

    def build_setting_list(
        self, *, app: App, actor_user_id: int, access_result: PlayerAccessResult | None = None,
    ) -> NodeSettingList:
        settings_manager = self.require_settings_manager(app)
        with self._settings_conflicts(), settings_manager.read_snapshot(actor_user_id) as snapshot:
            return self._setting_list(app, actor_user_id, settings_manager, snapshot, access_result)

    async def lookup_access_player(self, *, app: App, actor_user_id: int, query: PlayerLookup) -> AccessPlayer:
        await self._require_access(actor_user_id, Power_Level.sudo)
        if not isinstance(app, Minecraft):
            raise self._http_exception(400, "Player Access is unavailable for this game.")
        with self._settings_errors("lookup"):
            return await lookup_player(app, query.name)

    def reveal_setting(self, *, app: App, actor_user_id: int, reveal: SettingReveal) -> RevealedSetting:
        manager = self.require_settings_manager(app)
        with self._settings_conflicts(), manager.read_snapshot(actor_user_id) as snapshot:
            self._check_settings_revision(snapshot, reveal.revision)
            setting = next((item for item in snapshot.options if item.key == reveal.key), None)
            if setting is None or not setting.can_reveal(self._require_acl(), actor_user_id):
                raise self._http_exception(403, "You cannot reveal this setting.")
            return RevealedSetting(
                app_name=app.name, key=setting.key, revision=snapshot.revision,
                value=setting.spec.label_text(snapshot.loaded_value_for(setting)),
            )

    def _setting_list(
        self, app: App, actor_user_id: int, settings_manager: Settings_Manager, snapshot: SettingsSnapshot,
        access_result: PlayerAccessResult | None,
    ) -> NodeSettingList:
        acl = self._require_acl()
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
                "can_edit": acl.can(actor_user_id, Power_Level[field.permission_level]) and supports_edit(field),
                "shape": field.shape if field.shape.applies else field.shape.model_copy(
                    update={"applies": settings_manager.app.default_hints.applies},
                ),
            })
            for field in snapshot.structured_by_key.values()
        )
        if isinstance(app, (Minecraft, SevenDays)) and acl.can(actor_user_id, Power_Level.admin):
            editable = acl.can(actor_user_id, Power_Level.sudo)
            if isinstance(app, Minecraft):
                access = minecraft_access(app, editable=editable)
            else:
                unverified = access_result.unverified_bans if access_result else ()
                access = sevendays_access(app, editable=editable, unverified_bans=unverified)
            if access_result and (access_result.disconnects or access_result.failure):
                access = access.model_copy(update={
                    "disconnects": access_result.disconnects, "failure": access_result.failure,
                })
            structured += (access,)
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
            conditions=self._visible_conditions(settings_manager.app.conditions, entries),
            revision=snapshot.revision,
        )

    @staticmethod
    def _visible_conditions(
        rules: tuple[SettingCondition, ...], entries: tuple[NodeSettingEntry, ...],
    ) -> tuple[SettingCondition, ...]:
        """Keep activation accurate without publishing a read-only selector's other IDs."""
        if not rules:
            return ()
        restricted = {item.key: item.current_input_value for item in entries if item.hints.reference and not item.can_edit}
        if not restricted:
            return rules
        visible: list[SettingCondition] = []
        for rule in rules:
            if (current := restricted.get(rule.source)) is not None:
                rule = rule.model_copy(update={"values": (current,) if current in rule.values else ()})
            visible.append(rule)
        return tuple(visible)

    async def _require_access(self, actor_user_id: int, level: Power_Level) -> None:
        try:
            await self._require_acl().perm_check(actor_user_id, level)
        except PermissionError as error:
            raise self._http_exception(403, str(error)) from error

    async def setting_references(
        self, *, app: App, actor_user_id: int, query: SettingReferenceQuery,
    ) -> SettingReferencePage:
        """Authorise the owning field before looking up any instance data."""
        manager = self.require_settings_manager(app)
        settings = manager.app
        unavailable = "Unknown or unavailable setting reference."

        def binding() -> tuple[Setting[object] | StructuredSetting, DraftState]:
            with manager.reserve_storage(read_only=True):
                settings.require_loaded()
                expected = manager.draft_state(actor_user_id)
                item = settings.get_setting(query.key)
                if item is not None and item.key == query.key:
                    reference = item.spec.hints.reference
                    if (
                        not item.show_in_settings or item.redact_value
                        or reference is None or query.source != reference.source
                    ):
                        raise self._http_exception(404, unavailable)
                    return item, expected
                field = settings.structured_by_key().get(query.key)
                if field is None or query.source not in field.shape.reference_sources:
                    raise self._http_exception(404, unavailable)
                return field, expected

        def lookup() -> SettingReferencePage:
            with manager.reserve_storage(read_only=True):
                settings.require_loaded()
                if manager.draft_state(actor_user_id) != expected:
                    raise SettingsConflictError("Settings changed during reference lookup.")
                if not manager.is_active(actor_user_id, query.key):
                    raise self._http_exception(404, unavailable)
                inline = None
                if isinstance(field, Setting):
                    if settings.get_setting(query.key) is not field or field.edit_block_reason is not None:
                        raise self._http_exception(404, unavailable)
                    inline = field.spec.read_choices()
                elif not supports_edit(field):
                    raise self._http_exception(404, unavailable)
                options = inline.labels if inline is not None else settings.reference_options(query.source)
                return SettingReferencePage.search(query, options.items())

        try:
            field, expected = await run_blocking(binding)
            level = field.power_level if isinstance(field, Setting) else Power_Level[field.permission_level]
            await self._require_access(actor_user_id, level)
            return await run_blocking(lookup)
        except (ValueError, OSError):
            raise self._http_exception(409, "The reference catalogue is unavailable.") from None

    @contextmanager
    def _settings_errors(self, action: Literal["reload", "save", "lookup"]) -> Generator[None]:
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
        snapshot = await self._settings_snapshot(manager, actor_user_id, edit.revision)
        if edit.action == "reload":
            await self._require_access(actor_user_id, snapshot.required_level)
            with self._settings_errors("reload"):
                await manager.reload(actor_user_id, snapshot=snapshot)
        elif edit.structured and PLAYER_ACCESS_KEY in edit.structured.changes and isinstance(app, (Minecraft, SevenDays)):
            await self._require_access(actor_user_id, Power_Level.sudo)
            return await run_on_loop(
                self._runtime_loop(), lambda: self._save_player_access(app, manager, actor_user_id, snapshot, edit),
            )
        else:
            await self._save_edits(manager, actor_user_id, snapshot, edit, snapshot.page_options)
        return await run_blocking(self.build_setting_list, app=app, actor_user_id=actor_user_id)

    async def _save_player_access(
        self, app: Minecraft | SevenDays, manager: Settings_Manager, actor: int, snapshot: SettingsSnapshot, edit: SettingsEdit,
    ) -> NodeSettingList:
        if self._instance_maintenance is None or edit.structured is None:
            raise self._http_exception(409, "Player Access is unavailable.")
        access = edit.structured.changes[PLAYER_ACCESS_KEY]
        if access.op != "set":
            raise self._http_exception(400, "Player Access requires a list of changes.")
        with self._settings_errors("save"):
            requested = PlayerAccessEdit.model_validate(access.value)
            if isinstance(app, Minecraft):
                plan = await PlayerAccessPlan.prepare(app, requested)
                apply_live = partial(plan.apply_live, app)
            else:
                plan = await run_blocking(SevenDaysAccessPlan.prepare, app, requested)
                apply_live = partial(plan.apply_live, app)
        listing = partial(self.build_setting_list, app=app, actor_user_id=actor)
        if plan.disconnects:
            return await run_blocking(listing, access_result=PlayerAccessResult(disconnects=plan.disconnects))
        try:
            storage = app.reserve_player_access() if isinstance(app, SevenDays) else nullcontext()
            with self._instance_maintenance(app), storage:
                if plan.live != app.check_running() or plan.live != app.is_started:
                    raise SettingsConflictError("Server status changed. Review Player Access before saving.")
                await self._save_edits(manager, actor, snapshot, edit, snapshot.page_options, access=plan)
                result = await apply_live() if plan.live else PlayerAccessResult()
                audit_log(
                    f"{app.scope}.player_access", actor_user_id=actor, app_name=app.name, live=plan.live,
                    requested=[(item.player_id, item.role, item.enabled) for item in plan.changes], failed=bool(result.failure),
                )
                return await run_blocking(listing, access_result=result)
        except (RuntimeError, SettingsConflictError) as error:
            raise self._http_exception(409, str(error)) from None

    async def save_single_setting(
        self, app: App, actor_user_id: int, key: str, value: str, *, revision: str | None = None,
        return_snapshot: bool = False,
    ) -> SettingsSnapshot | None:
        """Apply one dedicated editor's change without committing pending Settings drafts."""
        manager = self.require_settings_manager(app)
        snapshot = await self._settings_snapshot(manager, actor_user_id, revision)
        if snapshot.pending_keys:
            raise self._http_exception(409, "Resolve pending Settings edits first.")
        edit = SettingsEdit(revision=snapshot.revision, action="save", values={key: value})
        return await self._save_edits(
            manager, actor_user_id, snapshot, edit, snapshot.options, return_snapshot=return_snapshot,
        )

    async def _save_edits(
        self, manager: Settings_Manager, actor_user_id: int, snapshot: SettingsSnapshot, edit: SettingsEdit,
        settings: tuple[Setting[object], ...], *, return_snapshot: bool = False,
        access: PlayerAccessPlan | SevenDaysAccessPlan | None = None,
    ) -> SettingsSnapshot | None:
        edits = [
            (item, item.spec.hints.submitted_text(edit.values[item.key]))
            for item in settings if item.key in edit.values
        ]
        if len(edits) != len(edit.values):
            raise self._http_exception(400, "Unknown or unavailable setting.")
        levels = [snapshot.required_level, *(item.power_level for item, _ in edits)]
        changes = edit.structured.changes if edit.structured else {}
        persist = None
        if access is not None:
            adapter = manager.app
            if not isinstance(adapter, (Minecraft_Settings, SevenDays_Settings)):
                raise self._http_exception(409, "Player Access is unavailable.")
            # Profile verification may have yielded since the original Player Access check.
            levels.append(Power_Level.sudo)
            changes = changes.copy()
            del changes[PLAYER_ACCESS_KEY]

            def persist_access(include_settings: bool) -> None:
                files = access.player_files()
                if include_settings:
                    adapter.save_structured(changes, snapshot=snapshot, access=files)
                elif files.contents:
                    atomic_write_files(files.contents, before_replace=files.check)

            persist = persist_access
        for key in changes:
            field = snapshot.structured_by_key.get(key)
            if field is None:
                raise self._http_exception(400, "Unknown or unavailable structured setting.")
            levels.append(Power_Level[field.permission_level])
        await self._require_access(actor_user_id, max(levels))
        with self._settings_errors("save"):
            return await manager.run_mutation(
                manager.save, actor_user_id, edits=edits, structured=changes, snapshot=snapshot,
                allow_reference_labels=False, return_snapshot=return_snapshot, persist=persist,
            )

    async def update_setting(
        self,
        *,
        app: App,
        setting_key: str,
        value: str,
        actor_user_id: int,
    ) -> NodeSettingMutationResult:
        settings_manager = self.require_settings_manager(app)
        expected = settings_manager.draft_state(actor_user_id)
        setting = self.resolve_setting(app=app, setting_key=setting_key)
        await self._require_access(actor_user_id, setting.power_level)

        try:
            await settings_manager.run_mutation(
                settings_manager.update_setting, actor_user_id, setting, setting.spec.hints.submitted_text(value),
                remember_input=True, allow_reference_labels=False, expected=expected,
            )
        except SettingsConflictError as error:
            raise self._http_exception(409, str(error)) from None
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
        return await run_blocking(self._setting_result, app, settings_manager, setting, actor_user_id)

    def _setting_result(
        self, app: App, settings_manager: Settings_Manager, setting: Setting[object], actor_user_id: int,
    ) -> NodeSettingMutationResult:
        with self._settings_conflicts(), settings_manager.read_snapshot(actor_user_id) as snapshot:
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
        snapshot = await self._settings_snapshot(settings_manager, actor_user_id)
        await self._require_access(actor_user_id, snapshot.required_level)
        with self._settings_errors("save"):
            await settings_manager.run_mutation(settings_manager.save, actor_user_id, snapshot=snapshot)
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
        settings_manager = self.require_settings_manager(app, for_reload=True)
        expected = settings_manager.draft_state(actor_user_id)
        await self._require_access(actor_user_id, settings_manager.required_reload_level(actor_user_id))
        with self._settings_errors("reload"):
            await settings_manager.reload(actor_user_id, snapshot=expected)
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

    async def list_logs[C: App_Config](self, app: App[C], actor_user_id: int) -> tuple[InstanceLog, ...]:
        await self._require_access(actor_user_id, LOG_ACCESS)
        restricted: frozenset[LogSource] = (
            frozenset() if self._require_acl().can(actor_user_id, Power_Level.root) else app.cfg.logs.root_only
        )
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
            stdout_tail = app.read_stdout_tail(max_lines=max_lines, max_bytes=LOG_PREVIEW_BYTES)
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

    def resolve_setting(self, *, app: App, setting_key: str) -> Setting[object]:
        setting = self.require_settings_manager(app).app.get_setting(setting_key)
        if setting is None or not setting.show_in_settings or setting.key.casefold() != setting_key.casefold():
            raise self._http_exception(404, f"Unknown setting: {setting_key}")
        return setting

    def require_settings_manager(self, app: App, *, for_reload: bool = False) -> Settings_Manager:
        settings_manager = app.settings
        if settings_manager is None:
            raise self._http_exception(
                404, f"{app.friendly} does not support settings."
            )
        if not for_reload and (warning := settings_manager.app.config_warning):
            raise self._http_exception(409, warning)
        return settings_manager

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
        can_edit = setting.edit_block_reason is None and acl.can(actor_user_id, setting.power_level)
        description = setting.desc
        if setting.edit_block_reason:
            description = f"{setting.edit_block_reason} {description}" if description else setting.edit_block_reason
        privacy = setting.privacy
        can_reveal = setting.can_reveal(acl, actor_user_id)
        hidden = setting.redact_value
        secret = privacy is not None and privacy.kind is PrivacyKind.SECRET
        value = snapshot.value_for(setting)
        pending = setting.key in snapshot.pending_originals
        spec = setting.spec
        if privacy is None:
            value_text = spec.label_text(value)
        elif secret:
            value_text = SECRET_MASK
        else:
            value_text = HIDDEN_MASK if can_reveal else RESTRICTED_MASKS[privacy.reveal_level]
        input_text = spec.serialise_value if spec.hints.reference else spec.input_text
        current_input = "" if hidden else input_text(value)
        restricted_id = current_input if spec.hints.reference and not can_edit else None
        choices = setting.choice_items()
        if choices and restricted_id is not None:
            # Retain the selected label and ID for dependent controls without listing other installed content.
            label = spec.choice_label_for_value(value)
            choices = ((label, value),) if label is not None and isinstance(value, str) else ()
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
            default_input_value=spec.serialise_value(setting.default) if can_edit and not hidden else None,
            description=description,
            paragraph=setting.paragraph,
            is_sensitive=secret,
            value_text=value_text,
            current_input_value=current_input,
            loaded_input_value=input_text(snapshot.loaded_value_for(setting)) if pending and not hidden else None,
            has_pending_value=pending,
            can_edit=can_edit,
            value_is_hidden=hidden,
            can_reveal_hidden_text=can_reveal,
            allows_text_input=not setting.strict_choice,
            allows_blank_input=setting.allows_blank_input,
            strict_choice=setting.strict_choice,
            choices=tuple(
                NodeSettingChoice(label=label, raw_value=raw_value)
                for label, raw_value in choices
            ),
            recent_inputs=setting.recent_inputs_for(actor_user_id) if can_edit else (),
            group_id=setting.group.name if setting.group is not None else None,
            group_label=setting.group.value if setting.group is not None else None,
            source_label=setting.source_label,
            forced_states=cls._setting_forced_states(setting, settings_manager=settings_manager, restricted_id=restricted_id),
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
        setting: Setting[object], *, settings_manager: Settings_Manager, restricted_id: str | None,
    ) -> tuple[NodeSettingForcedState, ...]:
        if setting.redact_value:
            return ()
        states: list[NodeSettingForcedState] = []
        for rule in setting.forced_state_rules:
            when_value = setting.normalise_declared_value(rule.when_value)
            trigger = setting.spec.serialise_value(when_value)
            if restricted_id is not None and trigger != restricted_id:
                continue
            for forced_state in rule.forced_states:
                target = settings_manager.app.get_setting(forced_state.setting_key)
                if target is None or not target.show_in_settings or target.redact_value:
                    continue
                value = target.normalise_declared_value(forced_state.value)
                states.append(NodeSettingForcedState(
                    when_value=trigger, setting_key=target.key,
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
            allows_text_input=not parameter.strict_choice,
            choices=tuple(
                NodeSettingChoice(label=label, raw_value=raw_value)
                for label, raw_value in parameter.choice_items()
            ),
            # Keep the node wire field for older clients. Browser history is private to the viewer.
            recent_inputs=(),
        )
