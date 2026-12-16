from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from image_gen import __version__
from image_gen.backends.mock import MockBackend, MockBehaviour
from image_gen.config import Settings
from image_gen.errors import Conflict, InvalidInput, JobNotFound, QueueFull
from image_gen.jobs.events import JobEvent
from image_gen.jobs.models import JobMeta
from image_gen.jobs.queue import JobManager
from image_gen.presets import load_presets
from image_gen.storage.images import validate_upload
from image_gen.storage.store import JobStore

ROOT = Path(__file__).resolve().parents[2]
FINISHED = {"done", "partial", "failed", "cancelled", "interrupted"}


def png(color: tuple[int, int, int] = (30, 90, 160)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (96, 64), color).save(out, format="PNG")
    return out.getvalue()


@dataclass
class Rig:
    manager: JobManager
    backend: MockBackend
    store: JobStore
    settings: Settings

    def spec(self, prompt: str = "add a bright red hat", attempts: int = 3, seed: int = 1000):  # type: ignore[no-untyped-def]  # returns JobSpec
        return self.manager.resolve_spec(
            prompt=prompt,
            negative=None,
            speed="balanced",
            attempts=attempts,
            seed=seed,
            megapixels=1.0,
        )

    async def submit(
        self, prompt: str = "add a bright red hat", attempts: int = 3, seed: int = 1000
    ) -> JobMeta:
        src = validate_upload(png(), max_bytes=10**7, max_pixels=10**8)
        return await self.manager.submit(self.spec(prompt, attempts, seed), src)

    async def wait(
        self, job_id: str, statuses: set[str] | None = None, timeout: float = 10
    ) -> JobMeta:
        wanted = statuses or FINISHED
        async with asyncio.timeout(timeout):
            while True:
                meta = self.store.get(job_id)
                if meta.status in wanted and self.manager.position(job_id) is None:
                    return meta
                await asyncio.sleep(0.01)


@pytest.fixture
async def make_rig(tmp_path: Path) -> AsyncIterator[Callable[..., Awaitable[Rig]]]:
    rigs: list[Rig] = []

    async def factory(
        behaviour: MockBehaviour | None = None, data_dir: Path | None = None, **settings: Any
    ) -> Rig:
        values: dict[str, Any] = {
            "data_dir": data_dir or tmp_path / "data",
            "backend": "mock",
            "log_format": "text",
        }
        values.update(settings)
        s = Settings(_env_file=None, **values)
        store = JobStore(s.data_dir, __version__)
        backend = MockBackend(behaviour or MockBehaviour())
        manager = JobManager(store, backend, s, load_presets(ROOT / "presets.yaml"))
        await manager.start()
        rig = Rig(manager, backend, store, s)
        rigs.append(rig)
        return rig

    yield factory
    for rig in rigs:
        await rig.manager.stop()


async def collect(manager: JobManager, job_id: str) -> list[JobEvent]:
    return [e async for e in manager.subscribe(job_id)]


async def test_three_attempts_give_three_distinct_saved_results(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig()
    meta = await rig.submit(attempts=3, seed=1000)
    done = await rig.wait(meta.id)
    assert done.status == "done"
    d = rig.store.jobs_dir / meta.id
    files = sorted(p.name for p in d.iterdir())
    assert files == [
        "meta.json",
        "result-1.png",
        "result-2.png",
        "result-3.png",
        "source.png",
        "thumb-1.webp",
        "thumb-2.webp",
        "thumb-3.webp",
        "thumb-source.webp",
    ]
    assert len({(d / f"result-{n}.png").read_bytes() for n in (1, 2, 3)}) == 3
    on_disk = json.loads((d / "meta.json").read_text())
    assert [a["seed"] for a in on_disk["attempts"]] == [1000, 1001, 1002]
    assert all(a["duration_s"] is not None and a["status"] == "done" for a in on_disk["attempts"])
    assert on_disk["preset"]["name"] == "balanced"
    assert on_disk["model"] == "mock"
    assert on_disk["app_version"] == __version__
    assert on_disk["workflow_sha256"]
    assert on_disk["started_at"] and on_disk["finished_at"]


async def test_free_runs_before_and_after_every_job(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig()
    meta = await rig.submit(attempts=2)
    await rig.wait(meta.id)
    kinds = [k for k in rig.backend.kinds() if k != "check"]
    assert kinds == ["free", "edit", "edit", "free"]


async def test_serial_queue_runs_one_job_at_a_time_and_reports_positions(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(delay_s=0.02, steps=3))
    a = await rig.submit("first", attempts=1, seed=10)
    b = await rig.submit("second", attempts=1, seed=20)
    c = await rig.submit("third", attempts=1, seed=30)
    assert [rig.manager.position(j.id) for j in (a, b, c)] in ([0, 1, 2], [None, 1, 2], [0, 1, 2])
    events_c = asyncio.create_task(collect(rig.manager, c.id))
    for j in (a, b, c):
        await rig.wait(j.id)
    seen = await events_c
    positions = [e.data["position"] for e in seen if e.type == "queued"]
    assert positions == sorted(positions, reverse=True)
    assert seen[0].type == "snapshot"
    assert seen[-1].type == "job_done"
    # strictly serial: free/edit/free blocks never interleave
    kinds = [k for k in rig.backend.kinds() if k != "check"]
    assert kinds == ["free", "edit", "free"] * 3
    prompts = [c.payload["prompt"] for c in rig.backend.calls if c.kind == "edit"]
    assert prompts == ["first", "second", "third"]


async def test_event_order_for_one_job(make_rig: Callable[..., Awaitable[Rig]]) -> None:
    rig = await make_rig(MockBehaviour(delay_s=0.01, steps=2))
    meta = await rig.submit(attempts=2)
    events = await collect(rig.manager, meta.id)
    types = [e.type for e in events]
    assert types[0] == "snapshot"
    assert types[-1] == "job_done"
    started = types.index("started")
    first_start = types.index("attempt_started")
    first_done = types.index("attempt_done")
    assert started < first_start < first_done
    assert types.count("attempt_done") == 2
    assert types.count("progress") == 4
    done_urls = [e.data["url"] for e in events if e.type == "attempt_done"]
    assert done_urls == [f"/jobs/{meta.id}/files/result-1", f"/jobs/{meta.id}/files/result-2"]


async def test_subscribing_to_a_finished_job_replays_state_then_ends(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig()
    meta = await rig.submit(attempts=1)
    await rig.wait(meta.id)
    events = await collect(rig.manager, meta.id)
    assert [e.type for e in events] == ["snapshot"]
    assert events[0].data["status"] == "done"
    assert events[0].data["attempts"][0]["url"].endswith("result-1")


async def test_partial_failure_keeps_other_results_and_retry_reuses_the_seed(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(fail_attempts={3}))
    meta = await rig.submit(attempts=5, seed=500)
    done = await rig.wait(meta.id)
    assert done.status == "partial"
    assert [a.status for a in done.attempts] == ["done", "done", "failed", "done", "done"]
    failed = done.attempt(3)
    assert failed.error_code == "backend_error"
    assert failed.error
    d = rig.store.jobs_dir / meta.id
    assert not (d / "result-3.png").exists()
    assert {n for n in (1, 2, 4, 5) if (d / f"result-{n}.png").exists()} == {1, 2, 4, 5}

    rig.backend.behaviour.fail_attempts.clear()
    before = len(rig.backend.calls)
    await rig.manager.retry_failed(meta.id)
    again = await rig.wait(meta.id)
    assert again.status == "done"
    retried = [c for c in rig.backend.calls[before:] if c.kind == "edit"]
    assert [(c.payload["attempt"], c.payload["seed"]) for c in retried] == [(3, 502)]
    kinds = [c.kind for c in rig.backend.calls[before:]]
    assert kinds == ["free", "edit", "free"]
    assert (d / "result-3.png").exists()


async def test_retry_rejected_when_nothing_failed_or_job_active(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig()
    meta = await rig.submit(attempts=1)
    await rig.wait(meta.id)
    with pytest.raises(Conflict):
        await rig.manager.retry_failed(meta.id)


async def test_attempt_timeout_is_recorded_and_the_next_attempt_runs(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(hang_attempts={2}, hang_timeout_s=0.05))
    meta = await rig.submit(attempts=3)
    done = await rig.wait(meta.id)
    assert done.status == "partial"
    assert done.attempt(2).error_code == "attempt_timeout"
    assert done.attempt(3).status == "done"
    assert "interrupt" in rig.backend.kinds()


async def test_backend_unavailable_mid_job_keeps_partial_results_and_next_job_works(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(unavailable_attempts={2, 3}))
    first = await rig.submit("one", attempts=3)
    done = await rig.wait(first.id)
    assert done.status == "partial"
    assert done.attempt(1).status == "done"
    assert done.attempt(2).error_code == "backend_unavailable"
    rig.backend.behaviour.unavailable_attempts.clear()  # ComfyUI is back, the app was not restarted
    second = await rig.submit("two", attempts=3)
    assert (await rig.wait(second.id)).status == "done"


async def test_all_attempts_failing_makes_the_job_failed(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(oom_attempts={1, 2}))
    meta = await rig.submit(attempts=2)
    done = await rig.wait(meta.id)
    assert done.status == "failed"
    assert {a.error_code for a in done.attempts} == {"out_of_memory"}


async def test_cancel_running_job_keeps_partial_results_frees_and_queue_continues(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(delay_s=0.03, steps=4))
    a = await rig.submit("cancel me", attempts=5, seed=1)
    b = await rig.submit("next job", attempts=1, seed=900)
    async for e in rig.manager.subscribe(a.id):
        if e.type == "attempt_done":
            break
    assert await rig.manager.cancel(a.id) is True
    cancelled = await rig.wait(a.id)
    assert cancelled.status == "cancelled"
    assert cancelled.attempt(1).status == "done"
    assert (rig.store.jobs_dir / a.id / "result-1.png").exists()
    assert {x.status for x in cancelled.attempts[1:]} == {"cancelled"}
    assert (await rig.wait(b.id)).status == "done"
    kinds = [k for k in rig.backend.kinds() if k != "check"]
    assert kinds[0] == "free" and kinds.count("free") == 4  # before+after, for both jobs
    first_job_kinds = kinds[: kinds.index("free", 1) + 1]
    assert first_job_kinds[-1] == "free"


async def test_cancel_a_queued_job(make_rig: Callable[..., Awaitable[Rig]]) -> None:
    rig = await make_rig(MockBehaviour(delay_s=0.05, steps=3))
    a = await rig.submit("long", attempts=1)
    b = await rig.submit("queued", attempts=2)
    assert await rig.manager.cancel(b.id) is True
    assert rig.manager.position(b.id) is None
    assert rig.store.get(b.id).status == "cancelled"
    await rig.wait(a.id)
    prompts = [c.payload["prompt"] for c in rig.backend.calls if c.kind == "edit"]
    assert prompts == ["long"]
    assert await rig.manager.cancel(b.id) is False  # already finished


async def test_delete_of_active_job_is_a_conflict_and_finished_job_can_go(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(delay_s=0.05, steps=3))
    a = await rig.submit(attempts=1)
    with pytest.raises(Conflict):
        rig.manager.delete(a.id)
    await rig.wait(a.id)
    rig.manager.delete(a.id)
    with pytest.raises(JobNotFound):
        rig.store.get(a.id)


async def test_queue_full(make_rig: Callable[..., Awaitable[Rig]]) -> None:
    rig = await make_rig(MockBehaviour(delay_s=0.05, steps=3), max_queue=2)
    await rig.submit(attempts=1)
    await rig.submit(attempts=1)
    with pytest.raises(QueueFull):
        await rig.submit(attempts=1)


async def test_history_survives_a_restart_and_running_jobs_become_interrupted(
    make_rig: Callable[..., Awaitable[Rig]], tmp_path: Path
) -> None:
    data = tmp_path / "persist"
    rig = await make_rig(data_dir=data)
    finished = await rig.submit("finished job", attempts=1)
    await rig.wait(finished.id)
    # simulate a crash mid-job: a meta file claiming "running"
    crashed = await rig.submit("crashed job", attempts=2)
    await rig.wait(crashed.id)
    meta = rig.store.get(crashed.id)
    meta.status = "running"
    meta.attempts[1].status = "running"
    rig.store.save_meta(meta)
    await rig.manager.stop()

    rig2 = await make_rig(data_dir=data)
    jobs, total = rig2.store.list(offset=0, limit=10)
    assert total == 2
    assert {j.id for j in jobs} == {finished.id, crashed.id}
    assert rig2.store.get(finished.id).status == "done"
    assert rig2.store.get(crashed.id).status == "interrupted"
    assert (rig2.store.jobs_dir / finished.id / "result-1.png").exists()


class FakeRestarter:
    def __init__(self, backend: MockBackend) -> None:
        self.backend = backend
        self.calls = 0

    async def restart(self) -> None:
        self.calls += 1
        self.backend.calls.append(
            __import__("image_gen.backends.mock", fromlist=["x"]).RecordedCall("restart", {}, 0.0)
        )


async def test_isolation_restart_restarts_after_each_job(tmp_path: Path) -> None:
    s = Settings(
        _env_file=None,
        data_dir=tmp_path / "d",
        backend="mock",
        isolation="restart",
        container_socket="/x.sock",
    )
    store = JobStore(s.data_dir, __version__)
    backend = MockBackend()
    restarter = FakeRestarter(backend)
    manager = JobManager(
        store, backend, s, load_presets(ROOT / "presets.yaml"), restarter=restarter
    )
    await manager.start()
    try:
        rig = Rig(manager, backend, store, s)
        for prompt in ("a", "b"):
            meta = await rig.submit(prompt, attempts=1)
            await rig.wait(meta.id)
        assert restarter.calls == 2
        kinds = [k for k in backend.kinds() if k != "check"]
        assert kinds == ["free", "edit", "free", "restart"] * 2
    finally:
        await manager.stop()


async def test_restarter_is_not_used_when_isolation_is_none(tmp_path: Path) -> None:
    s = Settings(_env_file=None, data_dir=tmp_path / "d", backend="mock")
    store = JobStore(s.data_dir, __version__)
    backend = MockBackend()
    restarter = FakeRestarter(backend)
    manager = JobManager(
        store, backend, s, load_presets(ROOT / "presets.yaml"), restarter=restarter
    )
    await manager.start()
    try:
        rig = Rig(manager, backend, store, s)
        await rig.wait((await rig.submit(attempts=1)).id)
        assert restarter.calls == 0
    finally:
        await manager.stop()


async def test_free_failure_in_strict_mode_fails_the_job_without_running_anything(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(fail_free=True))
    meta = await rig.submit(attempts=2)
    done = await rig.wait(meta.id)
    assert done.status == "failed"
    assert {a.error_code for a in done.attempts} == {"vram_not_released"}
    assert "edit" not in rig.backend.kinds()


async def test_free_failure_in_warn_mode_runs_and_records_a_warning(
    make_rig: Callable[..., Awaitable[Rig]],
) -> None:
    rig = await make_rig(MockBehaviour(fail_free=True), free_verify_mode="warn")
    meta = await rig.submit(attempts=1)
    done = await rig.wait(meta.id)
    assert done.status == "done"
    assert any(w.startswith("vram_not_released_before_job") for w in done.warnings)


async def test_ollama_is_unloaded_before_the_gpu_is_freed(tmp_path: Path) -> None:
    order: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        order.append(f"ollama {request.url.path}")
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "llama3"}]})
        return httpx.Response(200, json={})

    s = Settings(
        _env_file=None, data_dir=tmp_path / "d", backend="mock", ollama_url="http://ollama:11434"
    )
    backend = MockBackend()
    original_free = backend.free

    async def free() -> None:
        order.append("free")
        await original_free()

    backend.free = free  # type: ignore[method-assign]  # test hook
    store = JobStore(s.data_dir, __version__)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        manager = JobManager(
            store, backend, s, load_presets(ROOT / "presets.yaml"), ollama_client=client
        )
        await manager.start()
        try:
            rig = Rig(manager, backend, store, s)
            await rig.wait((await rig.submit(attempts=1)).id)
        finally:
            await manager.stop()
    assert order[:3] == ["ollama /api/ps", "ollama /api/generate", "free"]


async def test_two_jobs_are_independent(make_rig: Callable[..., Awaitable[Rig]]) -> None:
    rig = await make_rig()
    a = await rig.submit("alpha prompt", attempts=2, seed=111)
    b = await rig.submit("beta prompt", attempts=2, seed=222)
    await rig.wait(a.id)
    await rig.wait(b.id)
    ma, mb = rig.store.get(a.id), rig.store.get(b.id)
    assert ma.prompt == "alpha prompt" and mb.prompt == "beta prompt"
    assert [x.seed for x in ma.attempts] == [111, 112]
    assert [x.seed for x in mb.attempts] == [222, 223]
    da, db = rig.store.jobs_dir / a.id, rig.store.jobs_dir / b.id
    assert (da / "result-1.png").read_bytes() != (db / "result-1.png").read_bytes()


async def test_resolve_spec_validation(make_rig: Callable[..., Awaitable[Rig]]) -> None:
    rig = await make_rig()
    m = rig.manager
    ok: dict[str, Any] = {
        "prompt": "x",
        "negative": None,
        "speed": "fast",
        "attempts": 2,
        "seed": None,
        "megapixels": None,
    }
    spec = m.resolve_spec(**ok)
    assert spec.preset.name == "fast"
    assert 0 <= spec.base_seed < 2**31
    assert m.resolve_spec(**{**ok, "speed": None}).preset.name == "balanced"
    for bad in (
        {"prompt": "   "},
        {"prompt": "x" * 4001},
        {"speed": "turbo"},
        {"attempts": 0},
        {"attempts": 6},
        {"megapixels": 0},
        {"megapixels": 99},
        {"seed": -1},
        {"seed": 2**31},
        {"negative": "n" * 4001},
    ):
        with pytest.raises(InvalidInput):
            m.resolve_spec(**{**ok, **bad})


async def test_blank_seed_is_random_and_stored(make_rig: Callable[..., Awaitable[Rig]]) -> None:
    rig = await make_rig()
    seeds = {
        rig.manager.resolve_spec(
            prompt="x", negative=None, speed=None, attempts=1, seed=None, megapixels=None
        ).base_seed
        for _ in range(5)
    }
    assert len(seeds) > 1
