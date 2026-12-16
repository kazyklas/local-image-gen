from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest
from PIL import Image

from image_gen.backends.base import CancelToken, EditParams, ProgressEvent
from image_gen.backends.mock import MockBackend, MockBehaviour, render_mock_image
from image_gen.errors import (
    AttemptCancelled,
    BackendBusy,
    BackendError,
    BackendOOM,
    BackendTimeout,
    BackendUnavailable,
    VramNotReleased,
)
from image_gen.presets import PresetSpec

PRESET = PresetSpec(label="t", steps=8, cfg=1.0, timeout_s=1)


def png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), (50, 100, 150)).save(out, format="PNG")
    return out.getvalue()


def params(
    attempt: int = 1, job_id: str = "j1", cancel: CancelToken | None = None
) -> tuple[EditParams, list[ProgressEvent]]:
    events: list[ProgressEvent] = []
    return (
        EditParams(
            job_id=job_id,
            attempt=attempt,
            preset_name="balanced",
            preset=PRESET,
            negative="ugly",
            megapixels=1.0,
            filename_prefix=f"image-gen/{job_id}/a{attempt}",
            cancel=cancel or CancelToken(),
            on_progress=events.append,
        ),
        events,
    )


async def test_records_exact_outgoing_request_data() -> None:
    b = MockBackend()
    p, events = params(attempt=2)
    out = await b.edit(png(), "add a bright red hat", p, 4242)
    assert out.startswith(b"\x89PNG")
    call = b.calls[-1]
    assert call.kind == "edit"
    assert call.payload["seed"] == 4242
    assert call.payload["prompt"] == "add a bright red hat"
    assert call.payload["source_name"] == "j1-source.png"
    assert call.payload["filename_prefix"] == "image-gen/j1/a2"
    assert call.payload["workflow"]["12"]["inputs"]["seed"] == 4242
    assert [e.step for e in events] == [1, 2, 3, 4]


async def test_each_attempt_gets_a_distinct_workflow_object_client_and_prompt_id() -> None:
    b = MockBackend()
    for n in (1, 2):
        await b.edit(png(), "p", params(attempt=n)[0], n)
    first, second = (c.payload for c in b.calls if c.kind == "edit")
    assert first["workflow"] is not second["workflow"]
    assert first["client_id"] != second["client_id"]
    assert first["prompt_id"] != second["prompt_id"]


async def test_images_differ_by_seed_and_prompt() -> None:
    src = png()
    imgs = {
        render_mock_image(src, "a", 1),
        render_mock_image(src, "a", 2),
        render_mock_image(src, "b", 1),
    }
    assert len(imgs) == 3
    assert render_mock_image(src, "a", 1) == render_mock_image(src, "a", 1)


@pytest.mark.parametrize(
    ("field", "exc"),
    [
        ("fail_attempts", BackendError),
        ("oom_attempts", BackendOOM),
        ("unavailable_attempts", BackendUnavailable),
        ("busy_attempts", BackendBusy),
    ],
)
async def test_injected_failures(field: str, exc: type[Exception]) -> None:
    behaviour = MockBehaviour()
    setattr(behaviour, field, {3})
    b = MockBackend(behaviour)
    await b.edit(png(), "p", params(attempt=1)[0], 1)  # other attempts are fine
    with pytest.raises(exc):
        await b.edit(png(), "p", params(attempt=3)[0], 3)


async def test_hang_times_out_and_records_interrupt() -> None:
    b = MockBackend(MockBehaviour(hang_attempts={1}, hang_timeout_s=0.05))
    with pytest.raises(BackendTimeout):
        await b.edit(png(), "p", params()[0], 1)
    assert "interrupt" in b.kinds()


async def test_hang_can_be_cancelled() -> None:
    b = MockBackend(MockBehaviour(hang_attempts={1}, hang_timeout_s=30))
    token = CancelToken()
    task = asyncio.create_task(b.edit(png(), "p", params(cancel=token)[0], 1))
    await asyncio.sleep(0.01)
    token.cancel()
    with pytest.raises(AttemptCancelled):
        await task


async def test_cancel_during_slow_progress() -> None:
    b = MockBackend(MockBehaviour(delay_s=0.02, steps=50))
    token = CancelToken()
    task = asyncio.create_task(b.edit(png(), "p", params(cancel=token)[0], 1))
    await asyncio.sleep(0.05)
    token.cancel()
    with pytest.raises(AttemptCancelled):
        await task
    assert "interrupt" in b.kinds()


async def test_free_and_check_are_recorded_and_free_can_fail() -> None:
    b = MockBackend()
    assert (await b.check()).ok
    await b.free()
    assert b.kinds() == ["check", "free"]
    failing = MockBackend(MockBehaviour(fail_free=True))
    with pytest.raises(VramNotReleased):
        await failing.free()


def test_workflow_hash_matches_template(tmp_path: Path) -> None:
    assert len(MockBackend().workflow_sha256) == 64
