"""Browser tests: the real app (BACKEND=mock) in a subprocess + Playwright.

Browser choice: `E2E_CHROME=/path/to/chrome` uses that binary (needed on NixOS, where the
Playwright-downloaded Chromium cannot start); otherwise Playwright's own Chromium is used
(`playwright install chromium`, done by `make test-e2e`).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from helpers import AuthApp


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "/tests/e2e/" in str(item.fspath).replace("\\", "/"):
            item.add_marker(pytest.mark.e2e)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_app(
    tmp_path_factory: pytest.TempPathFactory, name: str, extra_env: dict[str, str]
) -> Iterator[tuple[str, Path]]:
    """Start the real app (BACKEND=mock) in a subprocess; yield (url, data directory)."""
    port = free_port()
    data = tmp_path_factory.mktemp(name)
    env = {
        **os.environ,
        "BACKEND": "mock",
        "DATA_DIR": str(data),
        "APP_PORT": str(port),
        "APP_HOST": "127.0.0.1",
        "LOG_FORMAT": "text",
        **extra_env,
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "image_gen"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{url}/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise RuntimeError("app did not start")
        yield url, data
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="session")
def base_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    for url, _data in _run_app(tmp_path_factory, "e2e-data", {}):
        yield url


# A throwaway value that only exists for the e2e app subprocess; not a real credential.
E2E_AUTH_TOKEN = "e2e-login-token-0123456789"


@pytest.fixture(scope="session")
def auth_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[AuthApp]:
    env = {"AUTH_TOKEN": E2E_AUTH_TOKEN, "AUTH_TOKEN_FILE": ""}
    for url, data in _run_app(tmp_path_factory, "e2e-auth-data", env):
        yield AuthApp(url=url, token=E2E_AUTH_TOKEN, data_dir=data)


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    chrome = os.environ.get("E2E_CHROME")
    with sync_playwright() as p:
        kwargs: dict[str, object] = {"headless": True}
        if chrome:
            kwargs["executable_path"] = chrome
        b = p.chromium.launch(**kwargs)  # type: ignore[arg-type]
        yield b
        b.close()


@pytest.fixture
def context(browser: Browser) -> Iterator[BrowserContext]:
    ctx = browser.new_context(viewport={"width": 1100, "height": 800}, accept_downloads=True)
    yield ctx
    ctx.close()


@pytest.fixture
def page(context: BrowserContext) -> Iterator[Page]:
    p = context.new_page()
    errors: list[str] = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    yield p
    assert not errors, f"browser console/page errors: {errors}"


@pytest.fixture(scope="session")
def sample_png(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from PIL import Image, ImageDraw

    path = tmp_path_factory.mktemp("img") / "sample.png"
    im = Image.new("RGB", (640, 480), (40, 80, 150))
    ImageDraw.Draw(im).ellipse((220, 120, 420, 320), fill=(240, 200, 60))
    im.save(path)
    return path
