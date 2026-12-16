"""Job level: cancelling while ComfyUI is busy with someone else's work (review finding D1)."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import httpx
from PIL import Image

from fakes.comfy_fake import ComfyFake, template_path
from image_gen import __version__
from image_gen.backends.comfyui import ComfyUIBackend
from image_gen.config import Settings
from image_gen.jobs.queue import JobManager
from image_gen.models_manifest import load_manifest
from image_gen.presets import load_presets
from image_gen.storage.images import validate_upload
from image_gen.storage.store import JobStore

ROOT = Path(__file__).resolve().parents[2]
FINISHED = {"done", "partial", "failed", "cancelled", "interrupted"}


def source_png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), (50, 90, 130)).save(out, format="PNG")
    return out.getvalue()


async def test_cancel_while_comfyui_is_busy_ends_the_job_cancelled_not_backend_busy(
    tmp_path: Path,
) -> None:
    manifest = load_manifest(ROOT / "models.json")
    fake = ComfyFake(manifest, foreign_polls=1_000_000)  # someone else's job never finishes
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        backend="mock",
        log_format="text",
        comfy_url="http://comfy:8188",
        workflow_path=template_path(),
        queue_wait_s=120,  # the old behaviour would have kept the job "running" this long
        vram_released_max_mb=1500,
    )
    store = JobStore(settings.data_dir, __version__)
    async with httpx.AsyncClient(transport=fake.transport()) as client:
        backend = ComfyUIBackend(
            settings, client, manifest, ws_connect=fake.ws_connect, poll_interval_s=0.01
        )
        manager = JobManager(store, backend, settings, load_presets(ROOT / "presets.yaml"))
        await manager.start()
        try:
            spec = manager.resolve_spec(
                prompt="p", negative=None, speed="balanced", attempts=2, seed=5, megapixels=1.0
            )
            meta = await manager.submit(
                spec, validate_upload(source_png(), max_bytes=10**7, max_pixels=10**8)
            )
            events = []
            async with asyncio.timeout(10):
                async for event in manager.subscribe(meta.id):
                    events.append(event)
                    if event.type == "waiting_backend":
                        break
                assert await manager.cancel(meta.id) is True
                while store.get(meta.id).status not in FINISHED or manager.position(meta.id):
                    await asyncio.sleep(0.01)
        finally:
            await manager.stop()

    done = store.get(meta.id)
    assert done.status == "cancelled"
    assert {a.status for a in done.attempts} == {"cancelled"}
    assert all(a.error_code != "backend_busy" for a in done.attempts)
    assert fake.find("/prompt") == [] and fake.find("/upload/image") == []
    waiting = [e for e in events if e.type == "waiting_backend"]
    assert waiting and waiting[0].data["attempt"] == 1
    assert 0 < waiting[0].data["seconds_left"] <= 120
    assert fake.paths().count("/free") == 2  # still freed before and after the job
