"""Serial in-memory job queue (one GPU, one worker) on top of the file-based store."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import secrets
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from PIL import Image

from image_gen.backends.base import Backend, CancelToken
from image_gen.config import Settings
from image_gen.errors import Conflict, ImageGenError, InvalidInput, QueueFull
from image_gen.jobs.events import EventHub, JobEvent
from image_gen.jobs.models import (
    ACTIVE_STATUSES,
    MAX_ATTEMPTS,
    JobMeta,
    JobMode,
    JobSpec,
    ParentRef,
    PresetSnapshot,
    aspect_ratio,
    utcnow,
)
from image_gen.jobs.runner import JobRunner, Restarter, attempt_url
from image_gen.presets import PresetFile, PresetSpec
from image_gen.storage.images import ValidatedImage, make_working_copy
from image_gen.storage.store import JobStore

RETENTION_INTERVAL_S = 6 * 3600
log = logging.getLogger("image_gen.jobs")

MAX_PROMPT_CHARS = 4000


@dataclass(frozen=True)
class _Entry:
    job_id: str
    only: frozenset[int] | None


def job_state(meta: JobMeta, position: int | None) -> dict[str, Any]:
    """JSON-friendly snapshot used by the API and as the first SSE event."""
    return {
        "id": meta.id,
        "status": meta.status,
        "position": position,
        "prompt": meta.prompt,
        "negative": meta.negative,
        "preset": meta.preset.name,
        "mode": meta.mode,
        "has_source": meta.source is not None,
        "base_seed": meta.base_seed,
        "attempts_requested": meta.attempts_requested,
        "created_at": meta.created_at.isoformat(),
        "warnings": list(meta.warnings),
        "attempts": [
            {
                "n": a.n,
                "seed": a.seed,
                "status": a.status,
                "error_code": a.error_code,
                "error": a.error,
                "duration_s": a.duration_s,
                "url": attempt_url(meta.id, a.n) if a.status == "done" else None,
                "thumb_url": f"/jobs/{meta.id}/files/thumb-{a.n}" if a.status == "done" else None,
            }
            for a in meta.attempts
        ],
    }


class JobManager:
    def __init__(
        self,
        store: JobStore,
        backend: Backend,
        settings: Settings,
        presets: PresetFile,
        ollama_client: httpx.AsyncClient | None = None,
        restarter: Restarter | None = None,
        on_finished: Callable[[JobMeta], None] | None = None,
    ) -> None:
        self.store = store
        self._on_finished = on_finished
        self._backend = backend
        self._settings = settings
        self._presets = presets
        self._hub = EventHub()
        self._runner = JobRunner(store, backend, settings, ollama_client, restarter, self._hub.emit)
        self._pending: deque[_Entry] = deque()
        self._wakeup = asyncio.Event()
        self._current: _Entry | None = None
        self._cancel: CancelToken | None = None
        self._worker: asyncio.Task[None] | None = None
        self._retention: asyncio.Task[None] | None = None

    # -------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        report = self.store.load_all()
        for problem in report.problems:
            log.warning("job directory skipped at start: %s", problem)
        self._worker = asyncio.create_task(self._work(), name="job-worker")
        if self._settings.retention_days is not None:  # never delete unless asked to
            self._retention = asyncio.create_task(self._retention_loop(), name="retention")

    async def _retention_loop(self) -> None:
        days = self._settings.retention_days
        assert days is not None
        while True:
            removed = await asyncio.to_thread(self.store.delete_older_than, days)
            if removed:
                log.info("retention: deleted %d job(s) older than %d days", removed, days)
            await asyncio.sleep(RETENTION_INTERVAL_S)

    def queue_depth(self) -> int:
        return len(self._pending) + (1 if self._current is not None else 0)

    async def stop(self) -> None:
        if self._retention is not None:
            self._retention.cancel()
            await asyncio.gather(self._retention, return_exceptions=True)
            self._retention = None
        if self._cancel is not None:
            self._cancel.cancel()
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None

    # ----------------------------------------------------------------- submit
    def resolve_spec(
        self,
        *,
        prompt: str,
        negative: str | None,
        speed: str | None,
        attempts: int,
        seed: int | None,
        megapixels: float | None,
        parent: ParentRef | None = None,
        mode: str = "edit",
        aspect: str | None = None,
    ) -> JobSpec:
        prompt = prompt.strip()
        if not prompt:
            raise InvalidInput("Please describe the edit you want.")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise InvalidInput(f"The prompt is longer than {MAX_PROMPT_CHARS} characters.")
        negative = (negative or "").strip() or None
        if negative is not None and len(negative) > MAX_PROMPT_CHARS:
            raise InvalidInput(f"The negative prompt is longer than {MAX_PROMPT_CHARS} characters.")
        name = speed or self._presets.default
        preset = self._presets.presets.get(name)
        if preset is None:
            raise InvalidInput(f"Unknown speed {name!r}.")
        if mode not in ("edit", "t2i"):
            raise InvalidInput(f"Unknown mode {mode!r}.")
        resolved_mode: JobMode = "t2i" if mode == "t2i" else "edit"
        if not 1 <= attempts <= MAX_ATTEMPTS:
            raise InvalidInput(f"Attempts must be between 1 and {MAX_ATTEMPTS}.")
        if seed is not None and not 0 <= seed < 2**31:
            raise InvalidInput("The seed must be a number from 0 to 2147483647.")
        base_seed = seed if seed is not None else secrets.randbelow(2**31 - MAX_ATTEMPTS)

        width = height = 0
        resolved: PresetSpec = preset
        if mode == "t2i":
            size = aspect_ratio(aspect or "1:1")
            if size is None:
                raise InvalidInput("Unknown aspect ratio.")
            if preset.t2i is None:
                raise InvalidInput(f"The {name} speed setting does not support text-to-image.")
            t2i = preset.t2i
            resolved = PresetSpec(
                label=preset.label,
                steps=t2i.steps,
                cfg=t2i.cfg,
                shift=t2i.shift,
                lora=t2i.lora,
                timeout_s=t2i.timeout_s,
                negative_effective=t2i.negative_effective,
            )
            width, height = size
            mp = min(1.0, self._settings.max_megapixels)
        else:
            mp = megapixels if megapixels is not None else min(1.0, self._settings.max_megapixels)
            if not 0 < mp <= self._settings.max_megapixels:
                raise InvalidInput(
                    f"Megapixels must be above 0 and at most {self._settings.max_megapixels:g}."
                )
        return JobSpec(
            prompt=prompt,
            negative=negative,
            preset=PresetSnapshot.of(name, resolved, mp),
            base_seed=base_seed,
            attempts_requested=attempts,
            parent=parent,
            mode=resolved_mode,
            width=width,
            height=height,
        )

    async def submit(self, spec: JobSpec, source: ValidatedImage | None) -> JobMeta:
        if len(self._pending) + (1 if self._current else 0) >= self._settings.max_queue:
            raise QueueFull()
        working: bytes | None = None
        size: tuple[int, int] | None = None
        if source is not None:
            working = await asyncio.to_thread(
                make_working_copy, source.data, spec.preset.megapixels
            )
            with Image.open(io.BytesIO(working)) as probe:
                size = probe.size
        meta = self.store.create(
            spec=spec,
            source=source,
            working=working,
            working_size=size,
            backend=self._backend.name,
            model=self._backend.model_label,
        )
        self._enqueue(_Entry(meta.id, None))
        self._emit_positions()
        return meta

    # ---------------------------------------------------------------- queries
    def position(self, job_id: str) -> int | None:
        """0 = running now, 1 = next ... None if not queued or running."""
        if self._current is not None and self._current.job_id == job_id:
            return 0
        offset = 1 if self._current is not None else 0
        for index, entry in enumerate(self._pending):
            if entry.job_id == job_id:
                return index + offset
        return None

    def state(self, job_id: str) -> dict[str, Any]:
        return job_state(self.store.get(job_id), self.position(job_id))

    # ---------------------------------------------------------------- actions
    async def cancel(self, job_id: str) -> bool:
        meta = self.store.get(job_id)
        if self._current is not None and self._current.job_id == job_id:
            if self._cancel is not None:
                self._cancel.cancel()
            return True
        for entry in list(self._pending):
            if entry.job_id == job_id:
                self._pending.remove(entry)
                for attempt in meta.attempts:
                    if attempt.status == "pending":
                        attempt.status = "cancelled"
                meta.status = "cancelled"
                meta.finished_at = utcnow()
                self.store.save_meta(meta)
                self._hub.emit(job_id, JobEvent("job_cancelled", {"status": "cancelled"}))
                self._emit_positions()
                return True
        return False

    async def retry_failed(self, job_id: str) -> JobMeta:
        meta = self.store.get(job_id)
        if meta.status in ACTIVE_STATUSES:
            raise Conflict("This job is still queued or running.")
        targets = frozenset(
            a.n for a in meta.attempts if a.status in {"failed", "cancelled", "interrupted"}
        )
        if not targets:
            raise Conflict("There is nothing to retry: every attempt succeeded.")
        if len(self._pending) + (1 if self._current else 0) >= self._settings.max_queue:
            raise QueueFull()
        for attempt in meta.attempts:
            if attempt.n in targets:  # same seed, fresh state
                attempt.status = "pending"
                attempt.error = attempt.error_code = None
                attempt.duration_s = None
        meta.status = "queued"
        meta.finished_at = None
        self.store.save_meta(meta)
        self._enqueue(_Entry(job_id, targets))
        self._emit_positions()
        return meta

    def delete(self, job_id: str) -> None:
        meta = self.store.get(job_id)
        if meta.status in ACTIVE_STATUSES or self.position(job_id) is not None:
            raise Conflict("This job is queued or running. Cancel it first.")
        self.store.delete(job_id)

    # -------------------------------------------------------------------- SSE
    async def subscribe(self, job_id: str) -> AsyncIterator[JobEvent]:
        """Snapshot of the current state first, then live events until the job ends."""
        queue = self._hub.register(job_id)
        try:
            meta = self.store.get(job_id)
        except ImageGenError:
            self._hub.unregister(job_id, queue)
            raise
        finished = meta.status not in ACTIVE_STATUSES and self.position(job_id) is None
        first = JobEvent("snapshot", job_state(meta, self.position(job_id)))
        async for event in self._hub.stream(job_id, queue, first, finished):
            yield event

    # -------------------------------------------------------------- internals
    def _enqueue(self, entry: _Entry) -> None:
        self._pending.append(entry)
        self._wakeup.set()

    def _emit_positions(self) -> None:
        for entry in self._pending:
            self._hub.emit(
                entry.job_id, JobEvent("queued", {"position": self.position(entry.job_id)})
            )

    async def _work(self) -> None:
        while True:
            if not self._pending:
                self._wakeup.clear()
                await self._wakeup.wait()
                continue
            entry = self._pending.popleft()
            self._current = entry
            self._cancel = CancelToken()
            self._emit_positions()
            try:
                await self._runner.run(entry.job_id, entry.only, self._cancel)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("job runner crashed; the queue keeps going")
                self._mark_crashed(entry.job_id)
            else:
                self._observe_finished(entry.job_id)
            finally:
                self._current = None
                self._cancel = None
                self._emit_positions()

    def _observe_finished(self, job_id: str) -> None:
        if self._on_finished is None:
            return
        with contextlib.suppress(ImageGenError):
            self._on_finished(self.store.get(job_id))

    def _mark_crashed(self, job_id: str) -> None:
        with contextlib.suppress(ImageGenError):
            meta = self.store.get(job_id)
            if meta.status in ACTIVE_STATUSES:
                for attempt in meta.attempts:
                    if attempt.status in {"pending", "running"}:
                        attempt.status = "failed"
                        attempt.error_code = "internal_error"
                        attempt.error = "The job crashed unexpectedly."
                meta.status = "failed"
                self.store.save_meta(meta)
                self._hub.emit(job_id, JobEvent("job_failed", {"status": "failed"}))
