"""Exercise node-owned update tasks with local release fixtures."""

import asyncio
from unittest.mock import AsyncMock, patch

from apps._config import SteamUpdateBranch
from apps._update_models import AppUpdateOperationKind, AppUpdateTarget
from apps._updater import AppUpdateOperationResult, SteamCmd_Update_Manager, Update_Manager


def reviewed_target(updater: Update_Manager, branch: str | None = None, *, confirm: bool = False) -> AppUpdateTarget:
    info = updater.info()
    return AppUpdateTarget(
        expected_branch_id=info.selected_branch_id, update_branch_id=branch or info.selected_branch_id,
        revision=info.revision, confirm_downgrade=confirm,
    )


async def discover_steam(updater: SteamCmd_Update_Manager, *branches: SteamUpdateBranch) -> None:
    steam = updater.app.cfg.steam_update
    assert steam is not None
    with patch("apps._steam._fetch_steam_update_branches", new=AsyncMock(return_value=branches or steam.branches)):
        await updater.refresh()


def start_update(
    updater: Update_Manager, kind: AppUpdateOperationKind, target: AppUpdateTarget,
) -> asyncio.Task[AppUpdateOperationResult]:
    updater.start_operation(updater.review(kind, target))
    task = updater._active_task
    assert task is not None
    return task
