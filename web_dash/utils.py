from __future__ import annotations

from _utils import format_player_capacity as _format_player_capacity
from apps._install_types import AppInstallProfile
from config import AppScopes


def _app_display_name(scope: str, profile: AppInstallProfile) -> str:
    if profile is not AppInstallProfile.STANDARD:
        profile.validate_scope(scope)
        return profile.display_name
    return AppScopes(scope).display_name if scope in AppScopes else scope


def _resolve_app_scope(*, app_name: str, app_scope: str | None) -> str:
    """Use explicit scope metadata, falling back to the app name's scope prefix."""
    if app_scope is not None and app_scope.strip():
        return app_scope.strip().casefold()
    return app_name.strip().split("_", maxsplit=1)[0].casefold()


def _format_uptime_seconds(total_seconds: int) -> str:
    remaining = max(0, int(total_seconds))
    days, remaining = divmod(remaining, 24 * 60 * 60)
    hours, remaining = divmod(remaining, 60 * 60)
    minutes, _seconds = divmod(remaining, 60)
    if days == 0 and hours == 0 and minutes == 0:
        return "<1m"
    parts: list[str] = []
    if days > 0:
        parts.append(f"{days}d")
    if hours > 0 or parts:
        parts.append(f"{hours}h")
    if minutes > 0 or parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def _is_executor_shutdown_error(error: BaseException) -> bool:
    return isinstance(error, RuntimeError) and "cannot schedule new futures after shutdown" in str(error)


def _http_exception(status_code: int, detail: str) -> Exception:
    from fastapi import HTTPException

    return HTTPException(status_code=status_code, detail=detail)


__all__: tuple[str, ...] = (
    "_app_display_name",
    "_format_player_capacity",
    "_format_uptime_seconds",
    "_http_exception",
    "_is_executor_shutdown_error",
    "_resolve_app_scope",
)
