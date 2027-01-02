"""Shared Chromium fixtures, layout checks and gestures for Portal pages."""

from __future__ import annotations

import os
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, contextmanager
from itertools import pairwise
from typing import TYPE_CHECKING, Final, cast

import pytest

if TYPE_CHECKING:
    from typing import Literal, Protocol

    from playwright.sync_api import Browser, BrowserType, Locator, Page, Route

    class TouchSession(Protocol):
        def send(
            self,
            method: Literal["Input.dispatchTouchEvent"],
            params: dict[str, object],
            /,
        ) -> object: ...


PREVIEW_LAUNCH_TIMEOUT_MS: Final = 15_000


@contextmanager
def chromium_session(
    *,
    browser_type: BrowserType | None = None,
    native_scrollbars: bool = False,
    timeout_ms: int | None = None,
) -> Generator[Browser]:
    """Launch an isolated browser, reusing the active Playwright driver when supplied."""
    from playwright.sync_api import sync_playwright

    with ExitStack() as stack:
        if browser_type is None:
            browser_type = stack.enter_context(sync_playwright()).chromium
        with browser_type.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
            ignore_default_args=["--hide-scrollbars"] if native_scrollbars else None,
            timeout=timeout_ms,
        ) as chromium:
            yield chromium


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with chromium_session() as chromium:
        yield chromium


@pytest.fixture
def page(browser: Browser) -> Iterator[Page]:
    with browser.new_page() as page:
        yield page


def mock_preview_api(page: Page, pattern: str, handler: Callable[[Route], None]) -> None:
    """Keep standalone Vite checks isolated from the configured Portal's transfer APIs."""
    page.route(pattern, handler)
    for path in ("/api/transfers/events", "/api/transfers"):
        page.route(f"**{path}", lambda route: route.fulfill(status=404))


@contextmanager
def touch_at(
    session: TouchSession, x: float, y: float, *, cancel: bool = False
) -> Generator[Callable[[float, float], None]]:
    """Hold a finger down and move it relative to the initial point."""

    def move(dx: float, dy: float) -> None:
        session.send(
            "Input.dispatchTouchEvent",
            {
                "type": "touchMove",
                "touchPoints": [{"x": x + dx, "y": y + dy}],
            },
        )

    session.send(
        "Input.dispatchTouchEvent",
        {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]},
    )
    try:
        yield move
    finally:
        session.send(
            "Input.dispatchTouchEvent", {"type": "touchCancel" if cancel else "touchEnd", "touchPoints": []}
        )


def swipe(session: TouchSession, *, x: float, y: float, dx: float, dy: float) -> None:
    """Move a finger by the requested displacement in CSS pixels."""
    steps = 4
    with touch_at(session, x, y) as move:
        for i in range(1, steps + 1):
            move(dx * i / steps, dy * i / steps)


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


def background_colour(control: Locator, pseudo: str | None = None) -> str:
    return cast(str, control.evaluate("(el, pseudo) => getComputedStyle(el, pseudo).backgroundColor", pseudo))


def foreground_rgba(control: Locator) -> list[int]:
    """Read sRGB bytes regardless of how the browser serialises the CSS colour."""
    return cast(list[int], control.evaluate("""element => {
        const context = new OffscreenCanvas(1, 1).getContext('2d');
        context.fillStyle = getComputedStyle(element).color;
        context.fillRect(0, 0, 1, 1);
        return [...context.getImageData(0, 0, 1, 1).data];
    }"""))


def assert_flush_toggle(control: Locator, *, checked: bool) -> None:
    """Check the visible state of a binary switch against its expected value."""
    from playwright.sync_api import expect

    rail = control.locator(".toggle-rail")
    expect(rail).to_be_visible()
    expect(rail).to_have_css("--rail-position", "1" if checked else "0")
    expect(rail).to_have_css("height", "10px")
    expect(rail.locator(".divider")).to_have_css("width", "3px")
    symbols = rail.locator(".mark svg")
    expect(symbols.nth(0 if checked else 1)).to_be_visible()
    expect(symbols.nth(1 if checked else 0)).to_be_hidden()


def assert_strip_pulses(strip: Locator) -> None:
    """Sample the fade deterministically. Mismatched CSS filter lists jump between endpoints."""
    samples = cast(list[list[str]], strip.locator(".pattern").evaluate("""pattern => {
        const animations = pattern.getAnimations({subtree: true});
        const surface = getComputedStyle(pattern);
        const centre = getComputedStyle(pattern, '::after');
        for (const animation of animations) animation.pause();
        const samples = [0, 0.25, 0.5].map(phase => {
            for (const animation of animations)
                animation.currentTime = animation.effect.getTiming().duration * phase;
            return [surface.filter, surface.opacity, centre.opacity];
        });
        for (const animation of animations) animation.play();
        return samples;
    }"""))
    for name, values in zip(("filter", "opacity", "centre opacity"), zip(*samples, strict=True), strict=True):
        assert len(set(values)) == len(samples), f"Running strip {name} did not fade smoothly: {values}"


def assert_strip_stale(strip: Locator) -> None:
    """A cached or disconnected strip dims the entire pattern and stops moving."""
    from playwright.sync_api import expect

    expect(strip.locator(".pattern")).to_have_css("opacity", "0.25")
    assert strip.evaluate("el => !el.getAnimations({subtree: true}).length")


def strip_directions(strip: Locator) -> list[int]:
    """Read each chevron track's direction along the long axis, including any reflection."""
    return cast(list[int], strip.evaluate("""strip => {
        const vertical = strip.offsetHeight > strip.offsetWidth;
        return [...strip.querySelectorAll('.flow')].map(track => {
            const [motion] = track.getAnimations({subtree: true});
            const end = new DOMMatrix(motion.effect.getKeyframes().at(-1).transform);
            const scale = getComputedStyle(track).scale;
            const sign = scale === 'none' ? 1 : Number(scale.split(' ')[vertical ? 1 : 0]);
            return Math.sign((vertical ? end.m42 : end.m41) * sign);
        });
    }"""))


def error_toast(page: Page, title: str | None = None) -> Locator:
    """Find an active error without matching cards that are fading out."""
    errors = page.locator(".notification-stack article[data-tone=negative]:not([inert])")
    return errors if title is None else errors.and_(page.get_by_role("article", name=title, exact=True))
