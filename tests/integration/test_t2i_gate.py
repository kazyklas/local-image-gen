"""Text-to-image needs model files that are optional downloads: when they are missing the
mode must be offered disabled and a t2i submit must be refused early with `model_missing`,
while edit jobs and the quality preset (no t2i LoRA) stay unaffected."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from fakes.comfy_fake import ComfyFake, template_path
from helpers import FINISHED, png, prime_csrf
from image_gen.api.app import create_app
from image_gen.backends.comfyui import ComfyUIBackend
from image_gen.config import Settings
from image_gen.models_manifest import load_manifest

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = load_manifest(ROOT / "models.json")
T2I_UNET = "qwen-image-2512-Q4_K_M.gguf"
T2I_LORA = "Qwen-Image-2512-Lightning-8steps-V1.0-bf16.safetensors"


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
        backend = ComfyUIBackend(
            settings, comfy_client, MANIFEST, ws_connect=None, poll_interval_s=0.01
        )
        app = create_app(settings, backend=backend)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://t"
            ) as client,
        ):
            await prime_csrf(client)
            yield client
        await comfy_client.aclose()

    return factory


def t2i_form(**extra: str) -> dict[str, str]:
    return {
        "prompt": "a lighthouse in a storm",
        "attempts": "1",
        "speed": "balanced",
        "seed": "5",
        "mode": "t2i",
        "aspect": "16:9",
        **extra,
    }


async def wait_done(client: httpx.AsyncClient, job_id: str) -> dict[str, Any]:
    async with asyncio.timeout(10):
        while True:
            state = (await client.get(f"/jobs/{job_id}/state")).json()
            if state["status"] in FINISHED and state["position"] is None:
                return state  # type: ignore[no-any-return]  # JSON
            await asyncio.sleep(0.01)


async def test_t2i_rejected_when_unet_missing(api: Any) -> None:
    fake = ComfyFake(MANIFEST)
    fake.missing_files = {T2I_UNET}
    async for client in api(fake):
        r = await client.post("/jobs", data=t2i_form())
        assert r.status_code == 409
        body = r.json()
        assert body["error"] == "model_missing"
        assert T2I_UNET in body["message"]
        assert "make models" in body["message"]
        assert (await client.get("/jobs")).json()["total"] == 0  # nothing was enqueued


async def test_t2i_rejected_when_only_preset_lora_missing(api: Any) -> None:
    fake = ComfyFake(MANIFEST)
    fake.missing_files = {T2I_LORA}
    async for client in api(fake):
        r = await client.post("/jobs", data=t2i_form(speed="balanced"))
        assert r.status_code == 409
        assert r.json()["error"] == "model_missing"
        assert T2I_LORA in r.json()["message"]
        # the quality preset carries no t2i LoRA: only the UNet matters there
        ok = await client.post("/jobs", data=t2i_form(speed="quality"))
        assert ok.status_code == 303


async def test_edit_jobs_still_accepted_when_t2i_models_missing(api: Any, tmp_path: Path) -> None:
    for i, missing in enumerate(({T2I_UNET}, {T2I_LORA})):
        fake = ComfyFake(MANIFEST)
        fake.missing_files = missing
        async for client in api(fake, data_dir=tmp_path / f"data-{i}"):
            r = await client.post(
                "/jobs",
                data={"prompt": "add a hat", "speed": "balanced", "attempts": "1"},
                files={"image": ("photo.jpg", png(), "image/jpeg")},
            )
            assert r.status_code == 303, r.text
            assert (await client.get("/jobs")).json()["total"] == 1


async def test_t2i_accepted_when_both_models_present(api: Any) -> None:
    async for client in api(ComfyFake(MANIFEST)):
        r = await client.post("/jobs", data=t2i_form())
        assert r.status_code == 303, r.text
        job_id = r.headers["location"].rsplit("/", 1)[-1]
        state = await wait_done(client, job_id)
        assert state["status"] == "done"
        assert state["mode"] == "t2i"


async def test_radio_disabled_when_t2i_models_missing(api: Any) -> None:
    fake = ComfyFake(MANIFEST)
    fake.missing_files = {T2I_UNET, T2I_LORA}
    async for client in api(fake):
        html = (await client.get("/", headers={"accept": "text/html"})).text
        assert 'value="t2i" disabled' in html
        assert 'id="t2i-unavailable"' in html  # the hint is rendered
        assert 'value="edit"' in html  # editing stays the offered default


async def test_radio_offered_when_t2i_models_present(api: Any) -> None:
    async for client in api(ComfyFake(MANIFEST)):
        html = (await client.get("/", headers={"accept": "text/html"})).text
        assert 'value="t2i" disabled' not in html
        assert 'id="t2i-unavailable"' not in html
