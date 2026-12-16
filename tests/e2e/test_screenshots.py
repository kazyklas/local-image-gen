"""Regenerates docs/screenshots/*.png (`make screenshots`). Not a behaviour test: it only
fails if a page cannot be rendered. Uses the mock backend and a synthetic image."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e

OUT = Path(__file__).resolve().parents[2] / "docs" / "screenshots"


def make_job(page: Page, base_url: str, sample: Path) -> None:
    page.goto(base_url)
    page.set_input_files("#image", sample)
    page.fill("#prompt", "Add a bright red hat")
    page.fill("#attempts", "3")
    page.click("#submit-button")
    page.wait_for_url(re.compile(r".*/jobs/[0-9a-f-]{36}$"))
    expect(page.locator("a[data-lightbox]")).to_have_count(3, timeout=15_000)


def test_screenshots(browser: Browser, base_url: str, sample_png: Path) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    ctx = browser.new_context(viewport={"width": 1100, "height": 760}, color_scheme="light")
    page = ctx.new_page()
    page.goto(base_url)
    page.screenshot(path=OUT / "new-edit.png")
    make_job(page, base_url, sample_png)
    page.screenshot(path=OUT / "job.png")
    page.locator("a[data-lightbox]").first.click()
    expect(page.locator("#lightbox")).to_be_visible()
    # the stage is blank until the full-size image has loaded: wait for real pixels
    page.wait_for_function(
        "() => { const i = document.getElementById('lb-image');"
        " return !!i && i.complete && i.naturalWidth > 0; }"
    )
    page.screenshot(path=OUT / "lightbox.png")
    page.keyboard.press("Escape")
    page.goto(f"{base_url}/history")
    page.screenshot(path=OUT / "history.png")
    ctx.close()

    mobile = browser.new_context(
        viewport={"width": 390, "height": 800}, is_mobile=True, has_touch=True, color_scheme="dark"
    )
    page = mobile.new_page()
    page.goto(base_url)
    page.screenshot(path=OUT / "new-edit-mobile-dark.png", full_page=True)
    mobile.close()
