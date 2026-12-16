from __future__ import annotations

import os
import stat
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest

from image_gen import __version__
from image_gen.api.app import create_app
from image_gen.backends.base import CheckItem, CheckResult
from image_gen.backends.mock import MockBackend
from image_gen.config import Settings


class FakeChecksBackend(MockBackend):
    """Mock backend whose check() result and call count are controllable."""

    def __init__(self, result: CheckResult) -> None:
        super().__init__()
        self.result = result
        self.check_calls = 0

    async def check(self) -> CheckResult:
        self.check_calls += 1
        return self.result


def ok_result() -> CheckResult:
    return CheckResult(ok=True, items=(CheckItem("comfyui_reachable", True, "ok", "error"),))


@pytest.fixture
def make_client(
    make_settings: Callable[..., Settings],
) -> Callable[..., AsyncIterator[httpx.AsyncClient]]:
    async def factory(
        backend: MockBackend, **overrides: object
    ) -> AsyncIterator[httpx.AsyncClient]:
        app = create_app(make_settings(**overrides), backend=backend)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                yield c

    return factory


async def test_healthz_is_ok(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": __version__}


async def test_readyz_ok_with_mock_backend(client: httpx.AsyncClient) -> None:
    r = await client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["ready"] is True
    assert body["reasons"] == []


async def test_readyz_503_names_failed_check(
    make_client: Callable[..., AsyncIterator[httpx.AsyncClient]],
) -> None:
    result = CheckResult(
        ok=False,
        items=(CheckItem("comfyui_unreachable", False, "connection refused", "error"),),
    )
    async for c in make_client(FakeChecksBackend(result)):
        r = await c.get("/readyz")
        assert r.status_code == 503
        body = r.json()
        assert body["ready"] is False
        assert body["reasons"] == ["comfyui_unreachable"]
        assert body["checks"][0]["detail"] == "connection refused"
        # liveness stays green: the process is fine, only generation would fail
        assert (await c.get("/healthz")).status_code == 200


async def test_readyz_warning_does_not_fail(
    make_client: Callable[..., AsyncIterator[httpx.AsyncClient]],
) -> None:
    result = CheckResult(
        ok=True,
        items=(
            CheckItem("comfyui_reachable", True, "ok", "error"),
            CheckItem("model_missing:lora-4step", False, "optional model absent", "warning"),
        ),
    )
    async for c in make_client(FakeChecksBackend(result)):
        r = await c.get("/readyz")
        assert r.status_code == 200
        body = r.json()
        assert body["ready"] is True
        assert body["warnings"] == ["model_missing:lora-4step"]


async def test_readyz_503_when_data_dir_not_writable(
    make_client: Callable[..., AsyncIterator[httpx.AsyncClient]], data_dir: Path
) -> None:
    os.chmod(data_dir, stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.access(data_dir, os.W_OK):
            pytest.skip("running as a user that ignores directory permissions")
        async for c in make_client(FakeChecksBackend(ok_result())):
            r = await c.get("/readyz")
            assert r.status_code == 503
            assert "data_not_writable" in r.json()["reasons"]
    finally:
        os.chmod(data_dir, stat.S_IRWXU)


async def test_readyz_low_disk_is_a_warning_only(
    make_client: Callable[..., AsyncIterator[httpx.AsyncClient]],
) -> None:
    async for c in make_client(FakeChecksBackend(ok_result()), min_free_disk_gb=10**9):
        r = await c.get("/readyz")
        assert r.status_code == 200
        assert "low_disk" in r.json()["warnings"]


async def test_readyz_result_is_cached_briefly(
    make_client: Callable[..., AsyncIterator[httpx.AsyncClient]],
) -> None:
    backend = FakeChecksBackend(ok_result())
    async for c in make_client(backend):
        for _ in range(3):
            assert (await c.get("/readyz")).status_code == 200
        assert backend.check_calls == 1


async def test_missing_optional_model_is_in_readyz_but_not_in_the_page_banner(
    make_client: Callable[..., AsyncIterator[httpx.AsyncClient]],
) -> None:
    result = CheckResult(
        ok=True,
        items=(
            CheckItem("comfyui_reachable", True, "ok", "error"),
            CheckItem("model_missing:lora-4step", False, "optional model absent", "warning"),
        ),
    )
    async for c in make_client(FakeChecksBackend(result)):
        assert (await c.get("/readyz")).json()["warnings"] == ["model_missing:lora-4step"]
        html = (await c.get("/", headers={"accept": "text/html"})).text
        assert "model_missing" not in html and "optional model absent" not in html
        assert "banner-warn" in html  # only the mock-backend banner remains
        assert "Warnings:" not in html


async def test_other_warnings_still_show_in_the_page_banner(
    make_client: Callable[..., AsyncIterator[httpx.AsyncClient]],
) -> None:
    async for c in make_client(FakeChecksBackend(ok_result()), min_free_disk_gb=10**9):
        html = (await c.get("/", headers={"accept": "text/html"})).text
        assert "Warnings:" in html and "low_disk" in html
