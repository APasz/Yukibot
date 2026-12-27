"""Opt-in Chromium regression checks: set YUKIBOT_BROWSER_CHECKS=1 to run."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import cast

import httpx2
import pytest


@pytest.fixture(scope="module")
def names_preview(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = cast(tuple[str, int], listener.getsockname())[1]
    url = f"http://127.0.0.1:{port}"
    log_path = tmp_path_factory.mktemp("names-preview") / "server.log"
    preview_env = {**os.environ, "BOT_PROFILE": "yuki"}
    # This is a standalone server, rather than NiceGUI's own pytest screen fixture.
    preview_env.pop("PYTEST_CURRENT_TEST", None)
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "checks.names_editor_browser_check", "--serve", str(port)],
            cwd=Path(__file__).resolve().parent.parent,
            env=preview_env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 30
            with httpx2.Client(timeout=0.5, trust_env=False) as client:
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        if client.get(f"{url}/saved").is_success:
                            break
                    except httpx2.TransportError:
                        pass
                    time.sleep(0.05)
                else:
                    pytest.fail(f"Names preview failed to start:\n{log_path.read_text()}")
            yield url
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@pytest.mark.skipif(os.environ.get("YUKIBOT_BROWSER_CHECKS") != "1", reason="Opt-in local Chromium check")
@pytest.mark.parametrize("width", [390, 1280])
def test_rapid_revert_view_switch_and_save(names_preview: str, width: int) -> None:
    from playwright.async_api import async_playwright, expect

    async def exercise() -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
            )
            try:
                page = await browser.new_page(viewport={"width": width, "height": 900})
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(names_preview)
                group = page.locator(".mod-names-group")
                # Exact labels matter: "Names" also partially matches "Filter names".
                raw = group.get_by_role("textbox", name="Names", exact=True)
                filter_input = group.get_by_role("textbox", name="Filter names", exact=True)
                list_tab = group.get_by_role("tab", name="List", exact=True)
                raw_tab = group.get_by_role("tab", name="Raw text", exact=True)
                save = group.get_by_role("button", name="Save group", exact=False)
                revert = group.get_by_role("button", name="Revert changes", exact=True)
                if width == 1280:
                    save_box, tab_box = await save.bounding_box(), await list_tab.bounding_box()
                    assert save_box and tab_box
                    assert max(save_box["y"], tab_box["y"]) < min(
                        save_box["y"] + save_box["height"], tab_box["y"] + tab_box["height"]
                    )
                else:
                    assert await list_tab.locator(".q-tab__content").evaluate(
                        "e => parseFloat(getComputedStyle(e).columnGap) > 0"
                    )

                for index in range(12):
                    await raw_tab.click()
                    await raw.fill(f"Discard {index},Bob")
                    await expect(revert).to_be_enabled()
                    await list_tab.click()
                    await revert.click()
                    await raw_tab.click()
                    names = [f"Name {index}", f"Other {index}", f"Name {index}"]
                    await raw.fill(",".join(names))
                    await expect(raw).to_have_value(",".join(names))
                    await save.click()
                    await expect(raw).to_have_value("\n".join(names))
                    await expect(save).to_be_disabled()
                    response = await page.request.get(f"{names_preview}/saved")
                    assert response.ok
                    assert await response.json() == names
                    await list_tab.click()
                    await expect(filter_input).to_have_value("")
                    await expect(group.locator(".mod-names-chip")).to_have_text(names)

                await raw_tab.click()
                await raw.fill("A" * 250)
                await expect(save).to_be_enabled()
                await list_tab.click()
                chip = group.locator(".mod-names-chip")
                await expect(chip).to_have_count(1)
                assert await chip.evaluate("e => e.scrollWidth <= e.clientWidth")
                assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert not errors
            finally:
                await browser.close()

    asyncio.run(exercise())


def _serve_preview(port: int) -> None:
    from nicegui import app, ui

    from apps._names import NameGroup
    from checks.storage_helpers import name_group
    from mod_web_theme import DEFAULT_MOD_WEB_THEME
    from web_dash.app_page_names import render_names_editor
    from web_dash.nicegui_protocols import _cast_mod_web_route_ui

    saved_names: tuple[str, ...] = ()
    initial = name_group("general", "General", ("Alice", "Bob", "Alice"))

    @app.get("/saved")
    def snapshot() -> list[str]:
        return list(saved_names)

    async def save(group: NameGroup, names: tuple[str, ...]) -> NameGroup:
        nonlocal saved_names
        await asyncio.sleep(0)
        saved_names = names
        return group.model_copy(update={"names": names})

    @ui.page("/")
    def preview() -> None:
        ui.add_head_html(DEFAULT_MOD_WEB_THEME.css())
        with ui.column().classes("w-full max-w-5xl mx-auto p-6"):
            render_names_editor(ui=_cast_mod_web_route_ui(ui), groups=(initial,), can_write=True, on_save=save)

    ui.run(host="127.0.0.1", port=port, reload=False, show=False)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", type=int, required=True, metavar="PORT")
    _serve_preview(cast(int, parser.parse_args().serve))
