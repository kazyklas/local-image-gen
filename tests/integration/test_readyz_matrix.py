from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes.comfy_fake import ComfyFake, template_path
from image_gen.api.app import create_app
from image_gen.backends.comfyui import ComfyUIBackend
from image_gen.config import Settings
from image_gen.models_manifest import load_manifest

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = load_manifest(ROOT / "models.json")
REQUIRED = [f.filename for f in MANIFEST.required()]


@pytest.fixture
def api(tmp_path: Path) -> Callable[..., AsyncIterator[httpx.AsyncClient]]:
    async def factory(fake: ComfyFake, **overrides: Any) -> AsyncIterator[httpx.AsyncClient]:
        values: dict[str, Any] = {
            "data_dir": tmp_path / "data",
            "comfy_url": "http://comfy:8188",
            "workflow_path": template_path(),
            "log_format": "text",
        }
        values.update(overrides)
        settings = Settings(_env_file=None, **values)
        comfy_client = httpx.AsyncClient(transport=fake.transport())
        backend = ComfyUIBackend(settings, comfy_client, MANIFEST, ws_connect=None)
        app = create_app(settings, backend=backend)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://t"
            ) as client,
        ):
            yield client
        await comfy_client.aclose()

    return factory


async def test_green_when_everything_is_in_place(api: Any) -> None:
    async for client in api(ComfyFake(MANIFEST)):
        r = await client.get("/readyz")
        assert r.status_code == 200
        body = r.json()
        assert body["ready"] is True
        assert body["reasons"] == []
        # the optional 4-step LoRA is not in the fake's file list -> warning only
        assert body["warnings"] == []


async def test_comfyui_stopped(api: Any) -> None:
    fake = ComfyFake(MANIFEST)
    fake.down = True
    async for client in api(fake):
        r = await client.get("/readyz")
        assert r.status_code == 503
        assert r.json()["reasons"] == ["comfyui_unreachable"]


async def test_gpu_not_visible(api: Any) -> None:
    fake = ComfyFake(MANIFEST)
    fake.no_gpu = True
    async for client in api(fake):
        r = await client.get("/readyz")
        assert r.status_code == 503
        assert r.json()["reasons"] == ["gpu_not_visible"]


@pytest.mark.parametrize("node", ["UnetLoaderGGUF", "TextEncodeQwenImageEditPlus"])
async def test_required_node_missing(api: Any, node: str) -> None:
    fake = ComfyFake(MANIFEST)
    fake.missing_nodes = {node}
    async for client in api(fake):
        r = await client.get("/readyz")
        assert r.status_code == 503
        assert f"node_missing:{node}" in r.json()["reasons"]


@pytest.mark.parametrize("filename", REQUIRED)
async def test_each_required_model_file_missing_is_named(api: Any, filename: str) -> None:
    fake = ComfyFake(MANIFEST)
    fake.missing_files = {filename}
    async for client in api(fake):
        r = await client.get("/readyz")
        assert r.status_code == 503
        assert r.json()["reasons"] == [f"model_missing:{filename}"]


async def test_optional_model_missing_is_a_warning(api: Any) -> None:
    fake = ComfyFake(MANIFEST)
    optional = next(f.filename for f in MANIFEST.files if f.optional)
    fake.missing_files = {optional}
    async for client in api(fake):
        r = await client.get("/readyz")
        assert r.status_code == 200
        assert r.json()["warnings"] == [f"model_missing:{optional}"]


async def test_low_disk_is_a_warning_not_a_failure(api: Any) -> None:
    async for client in api(ComfyFake(MANIFEST), min_free_disk_gb=10**9):
        r = await client.get("/readyz")
        assert r.status_code == 200
        assert r.json()["warnings"] == ["low_disk"]


async def test_index_page_shows_the_failing_checks(api: Any) -> None:
    fake = ComfyFake(MANIFEST)
    fake.missing_files = {REQUIRED[0]}
    async for client in api(fake):
        page = await client.get("/")
        assert page.status_code == 200
        assert "Not ready" in page.text
        assert REQUIRED[0] in page.text
