from __future__ import annotations

import lightbulb

import _errors
from _manager import (
    App_Manager,
    ManagedApp,
    ac_all_apps,
    ac_enabled_apps,
    ac_running_apps,
)
from _security import Access_Control
from cmd_app_common import (
    APP_MANAGE_ACTION_LEVELS,
    APP_MANAGE_CAPABILITY_PERMISSIONS,
    AppManageActionKind,
    AppManageCapability,
    AppManageLockActionKind,
    AppManageMode,
    AppManageState,
    AppManagementLock,
    CreateView,
    EditorStatus,
    LandingView,
    ModUploadRequestMeta,
    ModsView,
    PagedItems,
    RelayVoiceTargetService,
    SettingChoiceEntry,
    SettingChoicesView,
    SettingsView,
)
from cmd_app_console import (
    APP_CONSOLE_ACTION_LEVELS,
    AppConsoleActionKind,
    AppConsoleService,
    AppConsoleState,
    ConsoleActionExecutionView,
    ConsoleActionView,
    ac_console_apps,
    _console_action_result_status_text,
    _console_action_status_lines_for_view,
    _console_state_from_value,
    _console_state_value,
)
from cmd_app_manage import AppManageService, _state_from_value, _state_value, log
from cmd_app_manage_render import (
    GuildScopedChannelSummary,
    _all_apps,
    _app_capabilities,
    _app_extra_capability_labels,
    _app_option_description,
    _app_relay_lines,
    _app_status_lines,
    _default_relay_lines,
)
from web_dash.links import current_node_app_url


def _app_started_response_text(app: ManagedApp) -> str:
    lines: list[str] = [f"{app.friendly} Started!"]
    if (address := app.cfg.join_display_address) is not None:
        lines.append(f"Join: `{address}`")
    lines.extend(app.lifecycle_relay_description_lines(started=True))
    return "\n".join(lines)


group_app = lightbulb.Group("app", "App Management")


@group_app.register
class CMD_AppStop(
    lightbulb.SlashCommand,
    name="stop",
    description="Stop a running app",
    hooks=[lightbulb.prefab.sliding_window(15, 1, "global")],
):
    app = lightbulb.string("app", "Which running app to stop", autocomplete=ac_running_apps)  # pyright: ignore[reportArgumentType]

    @lightbulb.invoke
    async def invoke(self, ctx: lightbulb.Context, acl: Access_Control, manager: App_Manager) -> None:
        await acl.perm_check(ctx.user.id, acl.LvL.user)
        await ctx.defer()
        log.info(f"App.Stop; {self.app}: {ctx.user.display_name}")

        details = await manager.end(self.app)
        apps: list[str] = []
        for proc in details:
            try:
                apps.append(manager.get(proc).friendly)
            except ValueError:
                apps.append(proc)
        await ctx.respond(f"Ended: {', '.join(sorted(apps, key=str.lower))}" if apps else "No apps found running")


@group_app.register
class CMD_AppStart(
    lightbulb.SlashCommand,
    name="start",
    description="Start an enabled app",
    hooks=[lightbulb.prefab.sliding_window(30, 1, "global")],
):
    app = lightbulb.string("app", "Which app to start", autocomplete=ac_enabled_apps)  # pyright: ignore[reportArgumentType]

    @lightbulb.invoke
    async def invoke(
        self,
        ctx: lightbulb.Context,
        acl: Access_Control,
        app_editor: AppManageService,
        manager: App_Manager,
    ) -> None:
        del app_editor
        await acl.perm_check(ctx.user.id, acl.LvL.user)
        await ctx.defer()
        log.info(f"App.Start; {self.app}: {ctx.user.display_name}")

        app = manager.get(self.app)
        if blocker := manager.start_blocker(app):
            await ctx.respond(blocker.message)
            return
        await manager.launch(app)
        await ctx.respond(_app_started_response_text(app))


@group_app.register
class CMD_AppManage(
    lightbulb.SlashCommand,
    name="manage",
    description="Open the app manager",
    hooks=[lightbulb.prefab.sliding_window(30, 1, "global")],
):
    app = lightbulb.string("app", "App to manage", autocomplete=ac_all_apps, default=None)  # pyright: ignore[reportArgumentType]

    @lightbulb.invoke
    async def invoke(
        self,
        ctx: lightbulb.Context,
        acl: Access_Control,
        app_editor: AppManageService,
        manager: App_Manager,
    ) -> None:
        await acl.perm_check(ctx.user.id, acl.LvL.user)
        log.info(f"App.Manage; {self.app or '<landing>'}: {ctx.user.display_name}")
        if self.app is None:
            await app_editor.open_editor(ctx=ctx, acl=acl, manager=manager)
            return
        app = manager.get(self.app)
        await app_editor.open_editor(ctx=ctx, acl=acl, manager=manager, initial_app=app)


@group_app.register
class CMD_AppConsole(
    lightbulb.SlashCommand,
    name="console",
    description="Open curated console actions for an app",
):
    app = lightbulb.string("app", "App to control", autocomplete=ac_console_apps)  # pyright: ignore[reportArgumentType]

    @lightbulb.invoke
    async def invoke(
        self,
        ctx: lightbulb.Context,
        acl: Access_Control,
        console_editor: AppConsoleService,
        manager: App_Manager,
    ) -> None:
        await acl.perm_check(ctx.user.id, acl.LvL.user)
        log.info(f"App.Console; {self.app}: {ctx.user.display_name}")

        app = manager.get(self.app)
        if not app.supports_console_actions:
            raise _errors.UnsupportedConsole(f"{app.friendly} does not support console actions")
        await console_editor.open_editor(ctx=ctx, acl=acl, manager=manager, app=app)


__all__ = [
    "APP_CONSOLE_ACTION_LEVELS",
    "APP_MANAGE_ACTION_LEVELS",
    "APP_MANAGE_CAPABILITY_PERMISSIONS",
    "AppConsoleActionKind",
    "AppConsoleService",
    "AppConsoleState",
    "AppManageActionKind",
    "AppManageCapability",
    "AppManageLockActionKind",
    "AppManageMode",
    "AppManageService",
    "AppManageState",
    "AppManagementLock",
    "CMD_AppConsole",
    "CMD_AppManage",
    "CMD_AppStart",
    "CMD_AppStop",
    "ConsoleActionExecutionView",
    "ConsoleActionView",
    "CreateView",
    "EditorStatus",
    "GuildScopedChannelSummary",
    "LandingView",
    "ModUploadRequestMeta",
    "ModsView",
    "PagedItems",
    "RelayVoiceTargetService",
    "SettingChoiceEntry",
    "SettingChoicesView",
    "SettingsView",
    "_all_apps",
    "_app_capabilities",
    "_app_extra_capability_labels",
    "_app_option_description",
    "_app_relay_lines",
    "_app_started_response_text",
    "_app_status_lines",
    "_console_action_result_status_text",
    "_console_action_status_lines_for_view",
    "_console_state_from_value",
    "_console_state_value",
    "_default_relay_lines",
    "_state_from_value",
    "_state_value",
    "ac_console_apps",
    "current_node_app_url",
    "group_app",
]
