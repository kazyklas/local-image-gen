"""Real-GPU tests against the ComfyUI on this host (`make test-gpu`, manual only).

They prove what the fake cannot: that `/free` really lets VRAM go, that each job starts from a
released GPU, and that two different jobs share nothing. Needs ComfyUI at COMFY_URL
(default http://127.0.0.1:8188) with the models from `models.json`, and an otherwise idle GPU.
"""

from __future__ import annotations

import asyncio
import io
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image, ImageChops, ImageDraw

from helpers import FINISHED, prime_csrf
from image_gen.api.app import create_app
from image_gen.backends.base import EditParams
from image_gen.backends.comfyui import ComfyUIBackend
from image_gen.config import Settings

pytestmark = pytest.mark.gpu

COMFY_URL = os.environ.get("COMFY_URL", "http://127.0.0.1:8188")
MB = 1024 * 1024


def scene() -> bytes:
    """Synthetic test image drawn in code (no photo, nothing to license)."""
    im = Image.new("RGB", (1024, 768), (106, 168, 232))
    d = ImageDraw.Draw(im)
    d.ellipse((780, 70, 900, 190), fill=(255, 224, 90))
    d.ellipse((-200, 520, 700, 1100), fill=(70, 150, 70))
    d.rectangle((330, 400, 560, 590), fill=(200, 80, 60))
    d.polygon([(300, 400), (445, 300), (590, 400)], fill=(90, 50, 40))
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


class ProbingBackend(ComfyUIBackend):
    """The real backend, plus a record of torch VRAM in use at the moment each edit begins."""

    vram_at_edit_start: list[float]

    async def torch_used_mb(self) -> float:
        r = await self._client.get(f"{self._base}/system_stats")
        value = self._torch_used_mb(r.json())
        assert value is not None
        return value

    async def edit(self, image: bytes, prompt: str, params: EditParams, seed: int) -> bytes:
        if not hasattr(self, "vram_at_edit_start"):
            self.vram_at_edit_start = []
        self.vram_at_edit_start.append(await self.torch_used_mb())
        return await super().edit(image, prompt, params, seed)


@pytest.fixture
async def stack(
    tmp_path: Path,
) -> AsyncIterator[tuple[httpx.AsyncClient, ProbingBackend, Settings]]:
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        backend="comfyui",
        comfy_url=COMFY_URL,
        log_format="text",
    )
    comfy_client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))
    from image_gen.models_manifest import load_manifest

    backend = ProbingBackend(settings, comfy_client, load_manifest(settings.models_manifest_path))
    app = create_app(settings, backend=backend)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            await prime_csrf(client)
            yield client, backend, settings
    await comfy_client.aclose()


async def run_job(
    client: httpx.AsyncClient, prompt: str, seed: int, speed: str = "balanced"
) -> str:
    r = await client.post(
        "/jobs",
        data={"prompt": prompt, "attempts": "1", "speed": speed, "seed": str(seed)},
        files={"image": ("scene.png", scene(), "image/png")},
    )
    assert r.status_code == 303, r.text
    job_id = r.headers["location"].rsplit("/", 1)[-1]
    for _ in range(1200):  # up to 20 minutes
        state = (await client.get(f"/jobs/{job_id}/state")).json()
        if state["status"] in FINISHED:
            assert state["status"] == "done", state
            return job_id
        await asyncio.sleep(1)
    raise AssertionError("job did not finish in time")


async def image_of(client: httpx.AsyncClient, job_id: str) -> Image.Image:
    r = await client.get(f"/jobs/{job_id}/files/result-1")
    assert r.headers["content-type"] == "image/png"
    return Image.open(io.BytesIO(r.content)).convert("RGB")


async def test_readyz_is_green_on_the_real_stack(stack: Any) -> None:
    client, _, _ = stack
    ready = (await client.get("/readyz")).json()
    assert ready["ready"] is True, ready


async def test_two_different_jobs_each_start_from_released_vram(stack: Any) -> None:
    client, backend, settings = stack
    a = await run_job(client, "make it a snowy winter scene with falling snow", 111)
    b = await run_job(client, "turn it into a warm sunset with orange sky", 222)

    # 1. every job began with the GPU released (torch allocator nearly empty)
    assert len(backend.vram_at_edit_start) == 2
    for used in backend.vram_at_edit_start:
        assert used <= settings.vram_released_max_mb, backend.vram_at_edit_start
    # 2. and it is released again afterwards, as seen by the real /system_stats
    assert await backend.torch_used_mb() <= settings.vram_released_max_mb

    # 3. nothing of job A leaks into job B: different prompt+seed -> different picture
    img_a, img_b = await image_of(client, a), await image_of(client, b)
    assert img_a.size == img_b.size
    assert ImageChops.difference(img_a, img_b).getbbox() is not None
    # and both really are edits of the source, not copies of it
    source = Image.open(io.BytesIO(scene())).convert("RGB").resize(img_a.size)
    assert ImageChops.difference(img_a, source).getbbox() is not None

    # 4. the metadata records what was actually run
    meta = (await client.get(f"/jobs/{b}/settings")).json()
    assert meta["prompt"] == "turn it into a warm sunset with orange sky"
    assert meta["seed"] == 222


async def test_same_prompt_and_seed_reproduce_on_a_clean_context(stack: Any) -> None:
    """Determinism check: a clean context per run means (prompt, seed, preset) is repeatable."""
    client, _, _ = stack
    one = await run_job(client, "add a bright red hat on the roof", 7, speed="fast")
    other = await run_job(client, "make everything black and white", 8, speed="fast")
    again = await run_job(client, "add a bright red hat on the roof", 7, speed="fast")
    first, third = await image_of(client, one), await image_of(client, again)
    assert first.size == third.size
    diff = ImageChops.difference(first, third)
    # allow tiny GPU nondeterminism, but the picture must be the same one
    stats = sum(diff.convert("L").histogram()[16:])  # pixels differing by more than 15/255
    assert stats / (first.width * first.height) < 0.01
    assert ImageChops.difference(first, await image_of(client, other)).getbbox() is not None
