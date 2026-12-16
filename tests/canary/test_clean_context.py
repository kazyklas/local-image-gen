"""The canary: proves a run starts clean (spec 3.2). Runs in CI without a GPU.

Job A has a distinctive prompt; job B (unrelated prompt, same source) must not carry anything
of A in its outgoing requests: no prompt text, no seed, no file names; it must use a fresh
workflow copy and must have been preceded by a `/free` call. Run twice: against `MockBackend`
(recorded calls) and against the real `ComfyUIBackend` talking to the fake ComfyUI (HTTP level),
where the fake additionally models the asynchronous `/free`.
"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from fakes.comfy_fake import ComfyFake, FakeTime, template_path
from image_gen import __version__
from image_gen.backends.base import Backend
from image_gen.backends.comfyui import ComfyUIBackend
from image_gen.backends.mock import MockBackend
from image_gen.config import Settings
from image_gen.jobs.models import JobMeta
from image_gen.jobs.queue import JobManager
from image_gen.models_manifest import load_manifest
from image_gen.presets import load_presets
from image_gen.storage.images import validate_upload
from image_gen.storage.store import JobStore

ROOT = Path(__file__).resolve().parents[2]
PROMPT_A = "add a bright red hat"
PROMPT_B = "turn the background into a snowy mountain at dusk"
SEED_A, SEED_B = 1_000_000, 7_654_321
FINISHED = {"done", "partial", "failed", "cancelled", "interrupted"}


def source_png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (128, 96), (80, 120, 40)).save(out, format="PNG")
    return out.getvalue()


async def run_job(manager: JobManager, store: JobStore, prompt: str, seed: int) -> JobMeta:
    spec = manager.resolve_spec(
        prompt=prompt, negative=None, speed="balanced", attempts=2, seed=seed, megapixels=1.0
    )
    meta = await manager.submit(
        spec, validate_upload(source_png(), max_bytes=10**7, max_pixels=10**8)
    )
    async with asyncio.timeout(20):
        while store.get(meta.id).status not in FINISHED or manager.position(meta.id) is not None:
            await asyncio.sleep(0.01)
    return store.get(meta.id)


async def two_jobs(tmp_path: Path, backend: Backend, **settings: Any) -> tuple[JobMeta, JobMeta]:
    s = Settings(
        _env_file=None, data_dir=tmp_path / "data", backend="mock", log_format="text", **settings
    )
    store = JobStore(s.data_dir, __version__)
    manager = JobManager(store, backend, s, load_presets(ROOT / "presets.yaml"))
    await manager.start()
    try:
        a = await run_job(manager, store, PROMPT_A, SEED_A)
        b = await run_job(manager, store, PROMPT_B, SEED_B)
    finally:
        await manager.stop()
    assert a.status == "done" and b.status == "done"
    return a, b


def a_strings(a: JobMeta) -> list[str]:
    seeds = [str(x.seed) for x in a.attempts]
    return [PROMPT_A, "red hat", a.id, f"image-gen/{a.id}", f"{a.id}-source", *seeds]


async def test_canary_mock_backend(tmp_path: Path) -> None:
    backend = MockBackend()
    a, b = await two_jobs(tmp_path, backend)
    calls = [c for c in backend.calls if c.kind != "check"]
    b_edits = [c for c in calls if c.kind == "edit" and c.payload["job_id"] == b.id]
    a_edits = [c for c in calls if c.kind == "edit" and c.payload["job_id"] == a.id]
    assert len(b_edits) == 2 and len(a_edits) == 2

    # 1. none of A's prompt text, seeds or filenames appear anywhere in B's recorded requests
    b_blob = json.dumps([c.payload for c in b_edits], default=str)
    for needle in a_strings(a):
        assert needle not in b_blob, f"A's {needle!r} leaked into B's requests"

    # 2. B's workflow is a fresh object graph that carries only B's inputs
    a_ids = {c.payload["workflow_id"] for c in a_edits}
    for call in b_edits:
        assert call.payload["workflow_id"] not in a_ids
        wf = call.payload["workflow"]
        assert PROMPT_A not in json.dumps(wf)
        sampler = next(n for n in wf.values() if n["_meta"]["title"] == "Sampler")
        assert sampler["inputs"]["seed"] in {SEED_B, SEED_B + 1}
        assert sampler["inputs"]["seed"] != 42  # the template's seed is never used
    assert len({c.payload["client_id"] for c in a_edits + b_edits}) == 4
    assert len({c.payload["prompt_id"] for c in a_edits + b_edits}) == 4

    # 3. every job starts with a free call and ends with one
    first_b = calls.index(b_edits[0])
    assert calls[first_b - 1].kind == "free"
    assert calls[calls.index(b_edits[-1]) + 1].kind == "free"
    assert calls.index(a_edits[0]) - 1 == 0 and calls[0].kind == "free"
    assert calls[-1].kind == "free"


async def test_canary_comfyui_backend_at_http_level(tmp_path: Path) -> None:
    manifest = load_manifest(ROOT / "models.json")
    fake = ComfyFake(manifest, free_delay_polls=3)
    t = FakeTime()
    settings = Settings(
        _env_file=None,
        comfy_url="http://comfy:8188",
        workflow_path=template_path(),
        free_verify_timeout_s=30,
        vram_released_max_mb=1500,
        queue_wait_s=5,
    )
    async with httpx.AsyncClient(transport=fake.transport()) as client:
        backend = ComfyUIBackend(
            settings, client, manifest, ws_connect=fake.ws_connect, sleep=t.sleep, clock=t.clock
        )
        a, b = await two_jobs(tmp_path, backend, comfy_url="http://comfy:8188")

    # split the request log at B's first /free (the pre-job free of job B)
    paths = [r.path for r in fake.requests]
    free_positions = [i for i, p in enumerate(paths) if p == "/free"]
    assert len(free_positions) == 4  # before + after, for each of the two jobs
    b_start = free_positions[2]
    b_requests = fake.requests[b_start:]
    blob = "\n".join(
        r.path
        + json.dumps(r.query)
        + json.dumps(r.json, sort_keys=True, default=str)
        + (r.upload_name or "")
        for r in b_requests
    )
    for needle in a_strings(a):
        assert needle not in blob, f"A's {needle!r} leaked into B's HTTP requests"
    assert PROMPT_B in blob

    # B's first upload/prompt happened only after a /free request ...
    b_paths = [r.path for r in b_requests]
    assert b_paths[0] == "/free"
    assert b_paths.index("/free") < b_paths.index("/upload/image") < b_paths.index("/prompt")
    # ... and, because the fake's /free is asynchronous, only after VRAM was REALLY released
    # attempt 1 of each job starts on a clean GPU; attempt 2 is warm within the same job
    first_attempts = [fake.vram_at_prompt[0], fake.vram_at_prompt[2]]
    assert all(v <= 1500 for v in first_attempts), fake.vram_at_prompt
    assert fake.vram_at_prompt[1] > 1500  # sanity: the fake really keeps models warm in a job

    # fresh, never-reused ids across all attempts of both jobs
    client_ids = [r.json["client_id"] for r in fake.find("/prompt")]
    assert len(client_ids) == len(set(client_ids)) == 4
    assert len(fake.prompts) == 4
    # per-job file names and prefixes
    assert set(fake.uploads) == {f"{a.id}-source.png", f"{b.id}-source.png"}
    prefixes = [
        next(n for n in r.json["prompt"].values() if n["_meta"]["title"] == "Save")["inputs"][
            "filename_prefix"
        ]
        for r in fake.find("/prompt")
    ]
    assert prefixes == [
        f"image-gen/{a.id}/a1",
        f"image-gen/{a.id}/a2",
        f"image-gen/{b.id}/a1",
        f"image-gen/{b.id}/a2",
    ]
    # the last request of the whole run is the post-job free
    assert paths[free_positions[-1]] == "/free"
    assert fake.vram_mb <= 1500 or fake.free_flag  # last free was requested; applied on next read
