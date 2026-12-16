from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect

pytestmark = pytest.mark.e2e


def generate(
    page: Page, base_url: str, sample: Path, prompt: str = "add a red hat", n: int = 3
) -> None:
    page.goto(base_url)
    page.set_input_files("#image", sample)
    expect(page.locator("#preview")).to_be_visible()
    page.fill("#prompt", prompt)
    page.fill("#attempts", str(n))
    page.click("#submit-button")
    page.wait_for_url(re.compile(r".*/jobs/[0-9a-f-]{36}$"))


def test_upload_generate_and_browse_in_the_lightbox(
    page: Page, base_url: str, sample_png: Path
) -> None:
    generate(page, base_url, sample_png, n=3)
    tiles = page.locator("a[data-lightbox]")
    expect(tiles).to_have_count(3, timeout=15_000)  # filled in live over SSE
    expect(page.locator("#job-status .badge")).to_have_text("Done")

    tiles.first.click()
    dialog = page.locator("#lightbox")
    expect(dialog).to_be_visible()
    expect(page.locator("#lb-counter")).to_have_text("1 / 3")
    first_src = page.locator("#lb-image").get_attribute("src")

    page.keyboard.press("ArrowRight")
    expect(page.locator("#lb-counter")).to_have_text("2 / 3")
    assert page.locator("#lb-image").get_attribute("src") != first_src
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    expect(page.locator("#lb-counter")).to_have_text("3 / 3")  # wraps around

    # compare with the original: toggle button and hold
    page.click("#lb-toggle")
    expect(page.locator("#lb-image")).to_have_attribute("src", re.compile(r"/files/source$"))
    expect(page.locator("#lb-toggle")).to_have_attribute("aria-pressed", "true")
    page.click("#lb-toggle")
    expect(page.locator("#lb-image")).to_have_attribute("src", re.compile(r"/files/result-"))
    box = page.locator("#lb-hold").bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + 5, box["y"] + 5)
    page.mouse.down()
    expect(page.locator("#lb-image")).to_have_attribute("src", re.compile(r"/files/source$"))
    page.mouse.up()
    expect(page.locator("#lb-image")).to_have_attribute("src", re.compile(r"/files/result-"))

    with page.expect_download() as download:
        page.click("#lb-download")
    assert download.value.suggested_filename.endswith(".png")

    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(tiles.first).to_be_focused()  # focus returns to the opener


def test_generate_from_text_mode(page: Page, base_url: str) -> None:
    page.goto(base_url)
    expect(page.locator("#image-field")).to_be_visible()
    page.check('input[name="mode"][value="t2i"]')
    expect(page.locator("#image-field")).to_be_hidden()
    expect(page.locator("#aspect")).to_be_visible()
    expect(page.locator("#t2i-hint")).to_be_visible()
    page.fill("#prompt", "a lighthouse in a storm")
    page.fill("#attempts", "1")
    page.select_option("#aspect", "16:9")
    page.click("#submit-button")
    page.wait_for_url(re.compile(r".*/jobs/[0-9a-f-]{36}$"))
    expect(page.locator("#job-status .badge")).to_have_text("Done", timeout=15_000)
    tiles = page.locator("a[data-lightbox]")
    expect(tiles).to_have_count(1, timeout=15_000)
    # a text-to-image job has no original: no compare control in the lightbox
    tiles.first.click()
    dialog = page.locator("#lightbox")
    expect(dialog).to_be_visible()
    expect(page.locator("#lb-toggle")).to_be_hidden()
    expect(page.locator("#lb-hold")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    # switching back to edit restores the upload form
    page.goto(base_url)
    page.check('input[name="mode"][value="t2i"]')
    expect(page.locator("#image-field")).to_be_hidden()
    page.check('input[name="mode"][value="edit"]')
    expect(page.locator("#image-field")).to_be_visible()
    expect(page.locator("#aspect")).to_be_hidden()


def test_history_reuse_and_delete(page: Page, base_url: str, sample_png: Path) -> None:
    generate(page, base_url, sample_png, prompt="history candidate xyz", n=1)
    expect(page.locator("a[data-lightbox]")).to_have_count(1, timeout=15_000)
    page.click("text=History")
    card = page.locator(".history-card", has_text="history candidate xyz").first
    expect(card).to_be_visible()
    card.locator("a", has_text="Reuse settings").click()
    expect(page.locator("#prompt")).to_have_value("history candidate xyz")

    page.goto(f"{base_url}/history")
    page.once("dialog", lambda d: d.accept())
    count_before = page.locator(".history-card").count()
    page.locator(".history-card", has_text="history candidate xyz").first.locator(
        "[data-delete-job]"
    ).click()
    expect(page.locator(".history-card")).to_have_count(count_before - 1)  # page reloads


def test_empty_preview_and_error_boxes_take_no_space(page: Page, base_url: str) -> None:
    page.goto(base_url)
    expect(page.locator("#preview")).to_be_hidden()
    expect(page.locator("#form-error")).to_be_hidden()
    assert page.evaluate("document.getElementById('preview').getBoundingClientRect().height") == 0


def test_client_side_validation_messages(page: Page, base_url: str, tmp_path: Path) -> None:
    page.goto(base_url)
    page.click("#submit-button")
    expect(page.locator("#form-error")).to_have_text("Please choose an image first.")
    bad = tmp_path / "notes.txt"
    bad.write_text("not an image")
    page.set_input_files("#image", bad)
    expect(page.locator("#form-error")).to_have_text("Please choose a PNG, JPEG or WebP image.")


def test_negative_prompt_hint_follows_the_speed_setting(page: Page, base_url: str) -> None:
    page.goto(base_url)
    hint = page.locator("[data-negative-hint]")
    page.check('input[name="speed"][value="quality"]')
    expect(hint).to_be_hidden()
    page.check('input[name="speed"][value="balanced"]')
    expect(hint).to_be_visible()


def test_keyboard_only_can_reach_every_control_and_focus_is_visible(
    page: Page, base_url: str
) -> None:
    page.goto(base_url)
    seen: set[str] = set()
    for _ in range(25):
        page.keyboard.press("Tab")
        ident = page.evaluate(
            "document.activeElement.id || document.activeElement.name || document.activeElement.textContent.trim().slice(0, 20)"
        )
        seen.add(str(ident))
        outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
        assert outline != "none" or page.evaluate("document.activeElement === document.body")
    assert {
        "image",
        "prompt",
        "negative",
        "attempts",
        "seed",
        "megapixels",
        "submit-button",
    } <= seen


def test_no_horizontal_scroll_on_a_phone(browser: Browser, base_url: str, sample_png: Path) -> None:
    ctx = browser.new_context(
        viewport={"width": 360, "height": 740}, has_touch=True, is_mobile=True
    )
    page = ctx.new_page()
    try:
        for path in ("/", "/history"):
            page.goto(base_url + path)
            # clientWidth, not innerWidth: under mobile emulation innerWidth
            # inflates to match overflowing content, which would mask exactly
            # the overflow this test exists to catch.
            assert page.evaluate(
                "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
            ), path
        # checkboxes/radios are excluded: their <label> is the 44px touch target
        small = page.evaluate(
            "[...document.querySelectorAll('button, a.button, input:not([type=hidden]):not([type=radio]):not([type=checkbox]), textarea')]"
            ".filter(e => e.offsetParent !== null).filter(e => e.getBoundingClientRect().height < 43)"
            ".map(e => e.outerHTML.slice(0, 60))"
        )
        assert small == [], small
    finally:
        ctx.close()


def test_dark_and_light_color_schemes_keep_text_readable(browser: Browser, base_url: str) -> None:
    def luminance(rgb: list[float]) -> float:
        def f(c: float) -> float:
            c /= 255
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

        r, g, b = (f(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    for scheme in ("light", "dark"):
        ctx = browser.new_context(color_scheme=scheme)
        page = ctx.new_page()
        try:
            page.goto(base_url)
            colors = page.evaluate(
                "(() => { const p = (s) => getComputedStyle(document.querySelector(s));"
                " const rgb = (v) => v.match(/[\\d.]+/g).slice(0, 3).map(Number);"
                " return {fg: rgb(p('main h1').color), bg: rgb(p('body').backgroundColor),"
                " mut: rgb(p('.hint').color)}; })()"
            )
            for key in ("fg", "mut"):
                l1, l2 = luminance(colors[key]), luminance(colors["bg"])
                ratio = (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)
                assert ratio >= 4.5, (scheme, key, round(ratio, 2))
        finally:
            ctx.close()


def test_lightbox_swipe_focus_trap_no_external_requests_and_reduced_motion(
    browser: Browser, base_url: str, sample_png: Path
) -> None:
    ctx = browser.new_context(
        viewport={"width": 1100, "height": 800}, reduced_motion="reduce", accept_downloads=True
    )
    page = ctx.new_page()
    origin = re.escape(base_url)
    foreign: list[str] = []
    page.on(
        "request",
        lambda r: (
            foreign.append(r.url) if not re.match(rf"^({origin}|blob:|data:)", r.url) else None
        ),
    )
    try:
        generate(page, base_url, sample_png, n=3)
        tiles = page.locator("a[data-lightbox]")
        expect(tiles).to_have_count(3, timeout=15_000)
        tiles.first.click()
        expect(page.locator("#lightbox")).to_be_visible()
        expect(page.locator("#lb-counter")).to_have_text("1 / 3")

        # swipe left (drag >= 50 px) goes to the next picture, swipe right goes back
        box = page.locator("#lb-image").bounding_box()
        assert box is not None
        y = box["y"] + box["height"] / 2
        x = box["x"] + box["width"] / 2
        page.mouse.move(x + 60, y)
        page.mouse.down()
        page.mouse.move(x - 60, y, steps=5)
        page.mouse.up()
        expect(page.locator("#lb-counter")).to_have_text("2 / 3")
        page.mouse.move(x - 60, y)
        page.mouse.down()
        page.mouse.move(x + 60, y, steps=5)
        page.mouse.up()
        expect(page.locator("#lb-counter")).to_have_text("1 / 3")

        # Tab and Shift+Tab never leave the dialog
        for key in ["Tab"] * 12 + ["Shift+Tab"] * 12:
            page.keyboard.press(key)
            assert page.evaluate(
                "document.querySelector('#lightbox').contains(document.activeElement)"
            )

        # reduced motion: transitions are switched off
        assert (
            page.evaluate(
                "getComputedStyle(document.documentElement).getPropertyValue('--motion').trim()"
            )
            == "0ms"
        )
        page.keyboard.press("Escape")
        assert foreign == [], foreign  # nothing was requested from another origin
    finally:
        ctx.close()
