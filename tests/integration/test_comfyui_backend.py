from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from fakes.comfy_fake import ComfyFake, FakeTime, template_path
from image_gen.backends.base import CancelToken, EditParams, ProgressEvent, WaitEvent
from image_gen.backends.comfyui import ComfyUIBackend
from image_gen.config import Settings
from image_gen.errors import (
    AttemptCancelled,
    BackendBusy,
    BackendError,
    BackendOOM,
    BackendTimeout,
    BackendUnavailable,
    ModelMissing,
    VramNotReleased,
)
from image_gen.models_manifest import load_manifest
from image_gen.presets import LoraSpec, PresetSpec

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = load_manifest(ROOT / "models.json")
PRESET = PresetSpec(
    label="t", steps=8, cfg=1.0, lora=LoraSpec(name="lora.safetensors"), timeout_s=30
)


def source_png() -> bytes:
    import io

    out = io.BytesIO()
    Image.new("RGB", (64, 48), (10, 120, 200)).save(out, format="PNG")
    return out.getvalue()


def params(
    job_id: str = "job-A",
    attempt: int = 1,
    *,
    cancel: CancelToken | None = None,
    events: list[ProgressEvent] | None = None,
    preset: PresetSpec = PRESET,
) -> EditParams:
    sink = events if events is not None else []
    return EditParams(
        job_id=job_id,
        attempt=attempt,
        preset_name="balanced",
        preset=preset,
        negative=None,
        megapixels=1.0,
        filename_prefix=f"image-gen/{job_id}/a{attempt}",
        cancel=cancel or CancelToken(),
        on_progress=sink.append,
    )


class Env:
    def __init__(self, fake: ComfyFake, backend: ComfyUIBackend, time: FakeTime) -> None:
        self.fake, self.backend, self.time = fake, backend, time


@pytest.fixture
async def make_env() -> AsyncIterator[Callable[..., Env]]:
    clients: list[httpx.AsyncClient] = []

    def factory(fake: ComfyFake | None = None, **settings: Any) -> Env:
        fake = fake or ComfyFake(MANIFEST)
        values: dict[str, Any] = {
            "comfy_url": "http://comfy:8188",
            "queue_wait_s": 5,
            "free_verify_timeout_s": 20,
            "vram_released_max_mb": 1500,
            "workflow_path": template_path(),
        }
        values.update(settings)
        s = Settings(_env_file=None, **values)
        client = httpx.AsyncClient(transport=fake.transport())
        clients.append(client)
        t = FakeTime()
        backend = ComfyUIBackend(
            s, client, MANIFEST, ws_connect=fake.ws_connect, sleep=t.sleep, clock=t.clock
        )
        return Env(fake, backend, t)

    yield factory
    for c in clients:
        await c.aclose()


def workflow_of(rec: Any) -> dict[str, Any]:
    return rec.json["prompt"]  # type: ignore[no-any-return]  # untyped recorded JSON


def title(wf: dict[str, Any], t: str) -> dict[str, Any]:
    return next(n["inputs"] for n in wf.values() if n["_meta"]["title"] == t)


async def test_edit_happy_path_request_shape(make_env: Callable[..., Env]) -> None:
    env = make_env()
    events: list[ProgressEvent] = []
    png = await env.backend.edit(source_png(), "add a bright red hat", params(events=events), 777)
    assert png.startswith(b"\x89PNG")
    with Image.open(__import__("io").BytesIO(png)) as img:
        assert img.format == "PNG"
    paths = env.fake.paths()
    assert paths.index("/queue") < paths.index("/upload/image") < paths.index("/prompt")
    assert paths.index("/prompt") < paths.index("/view")
    up = env.fake.find("/upload/image")[0]
    assert up.upload_name == "job-A-source.png"
    assert up.form.get("type") == "input"
    assert up.form.get("overwrite") == "true"
    submit = env.fake.find("/prompt")[0]
    wf = workflow_of(submit)
    assert title(wf, "Sampler")["seed"] == 777
    assert title(wf, "Source image")["image"] == "job-A-source.png"
    assert title(wf, "Save")["filename_prefix"] == "image-gen/job-A/a1"
    assert submit.json["client_id"].startswith("image-gen-")
    assert [e.step for e in events] == [1, 2, 3, 4]
    assert events[-1] == ProgressEvent(1, 4, 4)


async def test_unique_client_id_and_prompt_id_never_reused(make_env: Callable[..., Env]) -> None:
    env = make_env()
    for attempt in (1, 2, 3):
        await env.backend.edit(source_png(), "p", params(attempt=attempt), 10 + attempt)
    client_ids = [r.json["client_id"] for r in env.fake.find("/prompt")]
    assert len(set(client_ids)) == 3
    assert len(env.fake.prompts) == 3  # three distinct prompt ids


async def test_fresh_workflow_each_attempt(make_env: Callable[..., Env]) -> None:
    env = make_env()
    await env.backend.edit(source_png(), "first prompt", params(attempt=1), 1)
    await env.backend.edit(source_png(), "second prompt", params(attempt=2), 2)
    a, b = (workflow_of(r) for r in env.fake.find("/prompt"))
    assert a is not b
    assert a["12"] is not b["12"]
    assert title(a, "Prompt")["prompt"] == "first prompt"
    assert title(b, "Prompt")["prompt"] == "second prompt"
    assert title(a, "Sampler")["seed"] != title(b, "Sampler")["seed"]


async def test_unique_filenames_and_prefix_per_job(make_env: Callable[..., Env]) -> None:
    env = make_env()
    await env.backend.edit(source_png(), "p", params(job_id="job-A"), 1)
    await env.backend.edit(source_png(), "p", params(job_id="job-B"), 2)
    assert set(env.fake.uploads) == {"job-A-source.png", "job-B-source.png"}
    prefixes = [title(workflow_of(r), "Save")["filename_prefix"] for r in env.fake.find("/prompt")]
    assert prefixes == ["image-gen/job-A/a1", "image-gen/job-B/a1"]


async def test_result_is_read_only_from_files_reported_for_that_prompt(
    make_env: Callable[..., Env],
) -> None:
    fake = ComfyFake(MANIFEST)
    fake.stale_output_first = True  # history lists a stale file of another job first
    env = make_env(fake)
    png = await env.backend.edit(source_png(), "p", params(), 5)
    assert png != b"STALE-FROM-ANOTHER-JOB"
    views = env.fake.find("/view")
    assert [v.query["subfolder"] for v in views] == ["image-gen/job-A"]


async def test_output_outside_our_prefix_is_an_error(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    env = make_env(fake)
    original = fake._history

    def wrong_prefix(prompt_id: str) -> httpx.Response:
        resp = original(prompt_id)
        data = resp.json()
        for entry in data.values():
            for out in entry.get("outputs", {}).values():
                out["images"][0]["subfolder"] = "someone/else"
        return httpx.Response(200, json=data)

    fake._history = wrong_prefix  # type: ignore[method-assign]  # test hook
    with pytest.raises(BackendError):
        await env.backend.edit(source_png(), "p", params(), 5)


async def test_non_png_result_is_rejected(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    fake.output_bytes_override = b"<html>not a png</html>"
    env = make_env(fake)
    with pytest.raises(BackendError):
        await env.backend.edit(source_png(), "p", params(), 5)


async def test_foreign_queue_wait_then_busy(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST, foreign_polls=10_000)
    env = make_env(fake, queue_wait_s=3)
    with pytest.raises(BackendBusy):
        await env.backend.edit(source_png(), "p", params(), 1)
    assert env.fake.find("/prompt") == []  # never submitted into a busy ComfyUI
    assert env.time.now - 1000.0 >= 3


async def test_foreign_queue_that_clears_lets_the_job_proceed(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST, foreign_polls=3)
    env = make_env(fake, queue_wait_s=60)
    png = await env.backend.edit(source_png(), "p", params(), 1)
    assert png.startswith(b"\x89PNG")
    assert fake.queue_reads >= 4


async def test_oom_is_mapped_to_backend_oom(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    fake.fail_with = "oom"
    env = make_env(fake)
    with pytest.raises(BackendOOM) as exc:
        await env.backend.edit(source_png(), "p", params(), 1)
    assert "memory" in exc.value.user_message.lower()


async def test_other_execution_error_is_a_backend_error(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    fake.fail_with = "error"
    env = make_env(fake)
    with pytest.raises(BackendError) as exc:
        await env.backend.edit(source_png(), "p", params(), 1)
    assert "KSampler" in (exc.value.detail or "")


async def test_comfy_down_is_backend_unavailable(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    fake.down = True
    env = make_env(fake)
    with pytest.raises(BackendUnavailable):
        await env.backend.edit(source_png(), "p", params(), 1)
    with pytest.raises(BackendUnavailable):
        await env.backend.free()


async def test_comfy_dies_mid_job_is_backend_unavailable(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST, run_polls=50)
    env = make_env(fake)
    original = fake._history
    calls = {"n": 0}

    def die_after_two(prompt_id: str) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] > 2:
            fake.down = True
            raise httpx.ConnectError("killed")
        return original(prompt_id)

    fake._history = die_after_two  # type: ignore[method-assign]  # test hook
    with pytest.raises(BackendUnavailable):
        await env.backend.edit(source_png(), "p", params(), 1)


async def test_missing_model_on_submit_maps_to_model_missing(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    env = make_env(fake)

    def reject(rec: Any) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": {"type": "prompt_outputs_failed_validation"},
                "node_errors": {"2": {"errors": [{"type": "value_not_in_list"}]}},
            },
        )

    fake._submit = reject  # type: ignore[method-assign]  # test hook
    with pytest.raises(ModelMissing):
        await env.backend.edit(source_png(), "p", params(), 1)


async def test_timeout_interrupts_and_deletes_only_own_prompt(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    fake.hang = True
    env = make_env(fake)
    short = PRESET.model_copy(update={"timeout_s": 5})
    with pytest.raises(BackendTimeout):
        await env.backend.edit(source_png(), "p", params(preset=short), 1)
    pid = next(iter(fake.prompts))
    assert fake.interrupted == [pid]
    assert fake.deleted == [pid]
    queue_posts = [r.json for r in fake.requests if r.path == "/queue" and r.method == "POST"]
    assert all("clear" not in body for body in queue_posts)


async def test_cancel_interrupts_and_raises(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    fake.hang = True
    env = make_env(fake)
    token = CancelToken()
    long_timeout = PRESET.model_copy(update={"timeout_s": 10_000})
    task = asyncio.create_task(
        env.backend.edit(source_png(), "p", params(cancel=token, preset=long_timeout), 1)
    )
    for _ in range(20):
        await asyncio.sleep(0)
    token.cancel()
    with pytest.raises(AttemptCancelled):
        await task
    pid = next(iter(fake.prompts))
    assert fake.interrupted == [pid]
    assert fake.deleted == [pid]


async def test_free_is_request_then_verify(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST, free_delay_polls=3)
    fake.vram_mb = 14_000
    env = make_env(fake)
    await env.backend.free()
    assert fake.paths().count("/free") == 1
    assert fake.find("/free")[0].json == {"unload_models": True, "free_memory": True}
    assert fake.paths().index("/free") < fake.paths().index("/system_stats")
    assert fake.paths().count("/system_stats") >= 3  # waited for the asynchronous flag
    assert fake.vram_mb <= 1500  # the proof: VRAM really is released when free() returns


async def test_free_times_out_when_vram_is_not_released(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST, free_never_applies=True)
    fake.vram_mb = 14_000
    env = make_env(fake, free_verify_timeout_s=5)
    with pytest.raises(VramNotReleased):
        await env.backend.free()


async def test_free_on_an_already_clean_gpu_still_posts_free(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST, free_never_applies=True)
    env = make_env(fake)  # vram already 200 MB
    await env.backend.free()
    assert fake.paths().count("/free") == 1


async def test_free_without_torch_stats_cannot_verify(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    env = make_env(fake, free_verify_timeout_s=2)
    original = fake._stats

    def no_torch() -> dict[str, Any]:
        stats = original()
        for dev in stats["devices"]:
            dev.pop("torch_vram_total")
            dev.pop("torch_vram_free")
        return stats

    fake._stats = no_torch  # type: ignore[method-assign]  # test hook
    with pytest.raises(VramNotReleased):
        await env.backend.free()


async def test_check_uses_the_http_checks(make_env: Callable[..., Env]) -> None:
    fake = ComfyFake(MANIFEST)
    env = make_env(fake)
    result = await env.backend.check()
    assert result.ok
    fake.missing_files = {"qwen_image_vae.safetensors"}
    result = await env.backend.check()
    assert not result.ok
    assert env.backend.model_label


def test_recorded_requests_are_json_serialisable() -> None:
    fake = ComfyFake(MANIFEST)
    assert json.loads(json.dumps(fake.all_request_text())) == ""


async def test_cancel_during_foreign_queue_wait_stops_without_submitting(
    make_env: Callable[..., Env],
) -> None:
    fake = ComfyFake(MANIFEST, foreign_polls=10_000)
    env = make_env(fake, queue_wait_s=60)
    cancel = CancelToken()
    waits: list[WaitEvent] = []

    def on_waiting(event: WaitEvent) -> None:
        waits.append(event)
        if len(waits) == 3:
            cancel.cancel()

    p = params(cancel=cancel)
    p = EditParams(**{**p.__dict__, "on_waiting": on_waiting})
    with pytest.raises(AttemptCancelled):
        await env.backend.edit(source_png(), "p", p, 1)
    assert env.fake.find("/prompt") == [] and env.fake.find("/upload/image") == []
    assert env.time.now - 1000.0 < 10  # stopped long before QUEUE_WAIT_S (60 s)


async def test_cancel_set_before_the_wait_does_not_even_look_at_the_queue(
    make_env: Callable[..., Env],
) -> None:
    env = make_env(ComfyFake(MANIFEST, foreign_polls=10_000), queue_wait_s=60)
    cancel = CancelToken()
    cancel.cancel()
    with pytest.raises(AttemptCancelled):
        await env.backend.edit(source_png(), "p", params(cancel=cancel), 1)
    assert env.fake.paths() == []


async def test_foreign_queue_wait_reports_the_countdown_then_zero(
    make_env: Callable[..., Env],
) -> None:
    fake = ComfyFake(MANIFEST, foreign_polls=3)
    env = make_env(fake, queue_wait_s=60)
    waits: list[WaitEvent] = []
    p = params()
    p = EditParams(**{**p.__dict__, "on_waiting": waits.append})
    await env.backend.edit(source_png(), "p", p, 1)
    assert [w.attempt for w in waits] == [1, 1, 1, 1]
    assert [w.seconds_left for w in waits] == [60, 59, 58, 0]  # 3 waits, then "over"


async def test_an_idle_queue_emits_no_waiting_event(make_env: Callable[..., Env]) -> None:
    env = make_env()
    waits: list[WaitEvent] = []
    p = params()
    p = EditParams(**{**p.__dict__, "on_waiting": waits.append})
    await env.backend.edit(source_png(), "p", p, 1)
    assert waits == []
