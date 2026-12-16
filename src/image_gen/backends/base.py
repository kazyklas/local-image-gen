"""The backend contract. The job runner knows nothing beyond this module."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from image_gen.presets import PresetSpec


@dataclass(frozen=True)
class CheckItem:
    """One readiness check. `name` is a stable machine code (e.g. `comfyui_unreachable`)."""

    name: str
    ok: bool
    detail: str
    severity: Literal["error", "warning"] = "error"


@dataclass(frozen=True)
class CheckResult:
    ok: bool  # True iff no error-severity item failed
    items: tuple[CheckItem, ...]

    @staticmethod
    def from_items(items: list[CheckItem]) -> CheckResult:
        ok = all(i.ok for i in items if i.severity == "error")
        return CheckResult(ok=ok, items=tuple(items))


@dataclass(frozen=True)
class ProgressEvent:
    attempt: int
    step: int
    total: int


@dataclass(frozen=True)
class WaitEvent:
    """The backend is waiting for a busy shared GPU service before it can start this attempt.

    `seconds_left` counts down to the give-up point; 0 means the wait is over.
    """

    attempt: int
    seconds_left: int


def _ignore_wait(_event: WaitEvent) -> None:
    return None


class CancelToken:
    """Thin wrapper over `asyncio.Event`; one per running job."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()


@dataclass(frozen=True)
class EditParams:
    job_id: str
    attempt: int  # 1-based
    preset_name: str
    preset: PresetSpec  # snapshot of the resolved preset
    negative: str | None
    megapixels: float
    filename_prefix: str  # f"image-gen/{job_id}/a{attempt}"
    cancel: CancelToken
    on_progress: Callable[[ProgressEvent], None]
    on_waiting: Callable[[WaitEvent], None] = _ignore_wait
    width: int = 0  # text-to-image latent size; 0 for edit jobs
    height: int = 0


class Backend(Protocol):
    """check / free / edit, by design. `aclose` releases connections."""

    name: str
    model_label: str
    comfy_version: str | None

    @property
    def workflow_sha256(self) -> str | None: ...
    async def check(self) -> CheckResult: ...

    async def free(self) -> None:
        """Release GPU memory and verify it; raise `VramNotReleased` if it did not happen."""
        ...

    async def edit(self, image: bytes, prompt: str, params: EditParams, seed: int) -> bytes:
        """Edit `image`; returns PNG bytes. Raises only `ImageGenError` subclasses."""
        ...

    async def generate(self, prompt: str, params: EditParams, seed: int) -> bytes:
        """Generate an image from text alone (no source); returns PNG bytes."""
        ...

    async def aclose(self) -> None: ...
