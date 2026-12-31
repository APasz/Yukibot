"""HTTP error copy and illustrations shared by every browser entry point."""

from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import cast

from fastapi.exceptions import RequestValidationError
from pydantic_core import ErrorDetails

from web_api.theme import BadgeTone
from .status_models import StatusPageConfiguration, StatusPageLink

_ILLUSTRATIONS = Path(__file__).resolve().parents[1] / "resources" / "artwork" / "cats" / "pages"


@lru_cache(maxsize=None)
def status_svg_markup(file_name: str, fallback_name: str | None = None) -> str:
    try:
        return (_ILLUSTRATIONS / file_name).read_text(encoding="utf-8").strip()
    except OSError:
        if fallback_name is None:
            raise
        return (_ILLUSTRATIONS / fallback_name).read_text(encoding="utf-8").strip()


def exception_detail_text(exception: Exception) -> str:
    message = str(exception).strip()
    name = type(exception).__name__
    return f"{name}: {message}" if message else name


def frontend_failure_configuration(*, retry_url: str = "", detail: str | None = None) -> StatusPageConfiguration:
    """A recoverable browser failure, independent of API and session availability."""
    return StatusPageConfiguration(
        title="Page could not load",
        support_text="The web interface ran into a problem. Try again to reopen this page, or return home.",
        badge_text="Interface unavailable",
        badge_tone="red",
        icon_markup=status_svg_markup("generic_error.svg"),
        detail_text=detail,
        detail_label="Browser error",
        retry_url=retry_url,
        actions=(StatusPageLink(label="Home", url="/mod-web"),),
    )


def http_error_detail_text(exception: Exception) -> str:
    detail: object = getattr(exception, "detail", None)
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    if isinstance(exception, RequestValidationError):
        details: list[str] = []
        for error in cast(Sequence[ErrorDetails], exception.errors()):
            location = ".".join(str(part) for part in error["loc"])
            message = error["msg"].strip()
            details.append(f"{location}: {message}" if location else message)
        if details:
            return "\n".join(details)
    return exception_detail_text(exception)


def http_error_configuration(
    *, status_code: int, exception: Exception | None = None, home_url: str = "/mod-web"
) -> StatusPageConfiguration:
    title = "Server error"
    support = "Something went wrong while opening this page. Try again or return home."
    tone: BadgeTone = "red"
    icon = "framework_error.svg"
    if status_code == 310:
        title = "Too many redirects"
        support = "This address keeps leading back to itself. Return home and open the page again."
        tone = "warn"
    elif status_code == 404:
        title = "Page not found"
        support = "This page may have moved, or the address may be incomplete. You can return home to find your way."
        tone = "grey"
        icon = "page_unavailable.svg"
    elif 400 <= status_code < 500:
        title = "Request could not be completed"
        support = "We could not open this page with the information provided. Return to the app and try again."
        tone = "warn"
        if status_code == 400:
            title = "Invalid request"
        elif status_code in {401, 403}:
            title = "Access denied"
            support = "Your current sign-in level does not allow access to this page."
            icon = "access_denied.svg"
        elif status_code == 429:
            title = "Too many requests"
            support = "There have been too many requests in a short time. Wait a moment, then try again."
    elif status_code in {502, 503, 504}:
        title = "Service unavailable" if status_code == 503 else "Connection interrupted"
        support = "The service is taking a break or having trouble responding. Please try again shortly."
    show_exception = (
        exception is not None and status_code >= 500 and not isinstance(getattr(exception, "detail", None), str)
    )
    return StatusPageConfiguration(
        title=title,
        support_text=support,
        badge_text=str(status_code),
        badge_tone=tone,
        icon_markup=status_svg_markup(icon, fallback_name="generic_error.svg"),
        detail_text=http_error_detail_text(exception) if exception is not None else None,
        detail_label="Exception" if show_exception else "Details",
        actions=(StatusPageLink(label="Home", url=home_url),),
    )
