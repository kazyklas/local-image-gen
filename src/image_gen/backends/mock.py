"""Mock backend: deterministic fake images, records every call, injectable failures.

Used for tests, the e2e suite and UI development (`BACKEND=mock`). It builds the real
workflow graph for every attempt (so tests can assert it is a fresh copy) and records the
exact "outgoing request" data: prompt, seed, file names, client/prompt ids, workflow identity.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from image_gen.backends.base import (
    CheckItem,
    CheckResult,
    EditParams,
    ProgressEvent,
)
from image_gen.backends.workflow import build_t2i_workflow, build_workflow, template_sha256
from image_gen.errors import (
    AttemptCancelled,
    BackendBusy,
    BackendError,
    BackendOOM,
    BackendTimeout,
    BackendUnavailable,
    VramNotReleased,
)

DEFAULT_TEMPLATE = Path(__file__).resolve().parents[3] / "workflows" / "image-edit.json"
DEFAULT_T2I_TEMPLATE = Path(__file__).resolve().parents[3] / "workflows" / "t2i.json"


@dataclass(frozen=True)
class RecordedCall:
    kind: str  # check | free | edit | generate | interrupt
    payload: dict[str, Any]
    ts: float


@dataclass
class MockBehaviour:
    """Attempt numbers (1-based, any job) that should misbehave, plus timing."""

    fail_attempts: set[int] = field(default_factory=set)
    oom_attempts: set[int] = field(default_factory=set)
    hang_attempts: set[int] = field(default_factory=set)
    unavailable_attempts: set[int] = field(default_factory=set)
    busy_attempts: set[int] = field(default_factory=set)
    fail_free: bool = False
    delay_s: float = 0.0  # per progress step ("slow progress")
    steps: int = 4
    hang_timeout_s: float | None = None  # None: use the preset timeout


class MockBackend:
    name = "mock"
    model_label = "mock"

    def __init__(
        self,
        behaviour: MockBehaviour | None = None,
        template: Path = DEFAULT_TEMPLATE,
        t2i_template: Path = DEFAULT_T2I_TEMPLATE,
    ) -> None:
        self.behaviour = behaviour or MockBehaviour()
        self.calls: list[RecordedCall] = []
        self.comfy_version: str | None = "mock"
        self._template = template
        self._t2i_template = t2i_template

    @property
    def workflow_sha256(self) -> str:
        return template_sha256(self._template)

    def _record(self, kind: str, **payload: Any) -> None:
        self.calls.append(RecordedCall(kind, payload, time.monotonic()))

    def kinds(self) -> list[str]:
        return [c.kind for c in self.calls]

    async def check(self) -> CheckResult:
        self._record("check")
        return CheckResult.from_items([CheckItem("mock_backend", True, "mock backend", "error")])

    async def free(self) -> None:
        self._record("free")
        if self.behaviour.fail_free:
            raise VramNotReleased(detail="mock: VRAM never dropped")

    async def edit(self, image: bytes, prompt: str, params: EditParams, seed: int) -> bytes:
        b = self.behaviour
        source_name = f"{params.job_id}-source.png"
        wf = build_workflow(
            source_filename=source_name,
            prompt=prompt,
            negative=params.negative,
            seed=seed,
            steps=params.preset.steps,
            cfg=params.preset.cfg,
            lora=params.preset.lora,
            shift=params.preset.shift,
            megapixels=params.megapixels,
            filename_prefix=params.filename_prefix,
            template=self._template,
        )
        self._record(
            "edit",
            job_id=params.job_id,
            attempt=params.attempt,
            seed=seed,
            prompt=prompt,
            negative=params.negative,
            filename_prefix=params.filename_prefix,
            source_name=source_name,
            image_sha256=hashlib.sha256(image).hexdigest(),
            workflow=wf,
            workflow_id=id(wf),
            client_id=f"image-gen-{uuid.uuid4().hex}",
            prompt_id=str(uuid.uuid4()),
        )
        n = params.attempt
        if n in b.busy_attempts:
            raise BackendBusy()
        if n in b.unavailable_attempts:
            raise BackendUnavailable()
        if n in b.hang_attempts:
            await self._hang(params)
        for step in range(1, b.steps + 1):
            if b.delay_s:
                await asyncio.sleep(b.delay_s)
            if params.cancel.cancelled:
                self._record("interrupt", job_id=params.job_id, attempt=n)
                raise AttemptCancelled()
            if n in b.oom_attempts and step == 2:
                raise BackendOOM(detail="mock: CUDA out of memory")
            if n in b.fail_attempts and step == 2:
                raise BackendError("Mock failure injected for this attempt.")
            params.on_progress(ProgressEvent(n, step, b.steps))
        return render_mock_image(image, prompt, seed)

    async def generate(self, prompt: str, params: EditParams, seed: int) -> bytes:
        b = self.behaviour
        wf = build_t2i_workflow(
            prompt=prompt,
            negative=params.negative,
            seed=seed,
            steps=params.preset.steps,
            cfg=params.preset.cfg,
            lora=params.preset.lora,
            shift=params.preset.shift,
            width=params.width,
            height=params.height,
            filename_prefix=params.filename_prefix,
            template=self._t2i_template,
        )
        self._record(
            "generate",
            job_id=params.job_id,
            attempt=params.attempt,
            seed=seed,
            prompt=prompt,
            negative=params.negative,
            filename_prefix=params.filename_prefix,
            width=params.width,
            height=params.height,
            workflow=wf,
            workflow_id=id(wf),
            client_id=f"image-gen-{uuid.uuid4().hex}",
            prompt_id=str(uuid.uuid4()),
        )
        n = params.attempt
        if n in b.busy_attempts:
            raise BackendBusy()
        if n in b.unavailable_attempts:
            raise BackendUnavailable()
        if n in b.hang_attempts:
            await self._hang(params)
        for step in range(1, b.steps + 1):
            if b.delay_s:
                await asyncio.sleep(b.delay_s)
            if params.cancel.cancelled:
                self._record("interrupt", job_id=params.job_id, attempt=n)
                raise AttemptCancelled()
            if n in b.oom_attempts and step == 2:
                raise BackendOOM(detail="mock: CUDA out of memory")
            if n in b.fail_attempts and step == 2:
                raise BackendError("Mock failure injected for this attempt.")
            params.on_progress(ProgressEvent(n, step, b.steps))
        return render_mock_image(None, prompt, seed)

    async def _hang(self, params: EditParams) -> None:
        timeout = self.behaviour.hang_timeout_s or float(params.preset.timeout_s)
        try:
            await asyncio.wait_for(params.cancel.wait(), timeout=timeout)
        except TimeoutError:
            self._record("interrupt", job_id=params.job_id, attempt=params.attempt)
            raise BackendTimeout() from None
        self._record("interrupt", job_id=params.job_id, attempt=params.attempt)
        raise AttemptCancelled()

    async def aclose(self) -> None:
        return None


def render_mock_image(source: bytes | None, prompt: str, seed: int) -> bytes:
    """A visibly distinct picture per (seed, prompt): tinted copy of the source plus a label.
    Without a source (text-to-image) the tint starts from a neutral plate."""
    digest = hashlib.sha256(f"{seed}:{prompt}".encode()).digest()
    tint = (digest[0], digest[1], digest[2])
    if source is None:
        base = Image.new("RGB", (512, 512), (40, 44, 52))
    else:
        with Image.open(io.BytesIO(source)) as src:
            base = src.convert("RGB")
        base.thumbnail((512, 512))
    overlay = Image.new("RGB", base.size, tint)
    img = Image.blend(base, overlay, 0.35)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, img.width, 18), fill=(0, 0, 0))
    draw.text((4, 3), f"MOCK seed={seed}", fill=(255, 255, 255))
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()
