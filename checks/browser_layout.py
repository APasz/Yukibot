"""Geometry checks shared by the Portal browser fixtures."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page


def assert_connected(*controls: Locator, stacked: bool = False, divider: int = 0) -> None:
    """Controls meet along one edge, allowing for a separately drawn divider in CSS pixels."""
    assert len(controls) >= 2
    axis, size, cross, extent = ("y", "height", "x", "width") if stacked else ("x", "width", "y", "height")
    boxes = [control.bounding_box() for control in controls]
    for first, second in pairwise(boxes):
        assert first and second
        assert first[axis] + first[size] + divider == pytest.approx(second[axis], abs=0.5)
        assert first[cross] == pytest.approx(second[cross], abs=0.5)
        assert first[extent] == pytest.approx(second[extent], abs=0.5)


def error_toast(page: Page, title: str | None = None) -> Locator:
    """Find an active error without matching cards that are fading out."""
    errors = page.locator(".notification-stack article[data-tone=negative]:not([inert])")
    return errors if title is None else errors.and_(page.get_by_role("article", name=title, exact=True))
