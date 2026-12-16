"""The clean-context sequence for one job.

    1  unload Ollama models (optional)           2  backend.free()  (request + verified)
    3  for each attempt: explicit seed, working image rebuilt from `source.<ext>` bytes,
       backend.edit(), result copied into the job dir (attempt failure != job failure)
    4  finally: backend.free() again - always, also after cancel/failure
    5  ISOLATION=restart: restart the ComfyUI container

No state is carried from one job to the next: everything is read from the job's own files.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Protocol

import httpx

from image_gen.backends.base import Backend, CancelToken, EditParams, ProgressEvent, WaitEvent
from image_gen.backends.ollama_unload import unload_ollama
from image_gen.config import Settings
from image_gen.errors import (
    AttemptCancelled,
    ImageGenError,
    JobNotFound,
    VramNotReleased,
)
from image_gen.jobs.events import JobEvent
from image_gen.jobs.models import AttemptMeta, JobMeta, utcnow
from image_gen.logging import job_id_var
from image_gen.storage.images import make_working_copy
from image_gen.storage.store import JobStore

log = logging.getLogger("image_gen.runner")

Emit = Callable[[str, JobEvent], None]


class Restarter(Protocol):
    async def restart(self) -> None: ...


def attempt_url(job_id: str, n: int) -> str:
    return f"/jobs/{job_id}/files/result-{n}"


class JobRunner:
    def __init__(
        self,
        store: JobStore,
        backend: Backend,
        settings: Settings,
        ollama_client: httpx.AsyncClient | None,
        restarter: Restarter | None,
        emit: Emit,
    ) -> None:
        self._store = store
        self._backend = backend
        self._settings = settings
        self._ollama = ollama_client
        self._restarter = restarter
        self._emit = emit

    # ------------------------------------------------------------------ public
    async def run(self, job_id: str, only: frozenset[int] | None, cancel: CancelToken) -> None:
        token = job_id_var.set(job_id)
        try:
            await self._run(job_id, only, cancel)
        finally:
            job_id_var.reset(token)

    # ---------------------------------------------------------------- internals
    async def _run(self, job_id: str, only: frozenset[int] | None, cancel: CancelToken) -> None:
        meta = self._store.get(job_id)
        meta.status = "running"
        meta.started_at = meta.started_at or utcnow()
        meta.finished_at = None
        meta.comfy_version = self._backend.comfy_version
        try:
            meta.workflow_sha256 = self._backend.workflow_sha256
        except OSError:
            meta.workflow_sha256 = None
        self._store.save_meta(meta)
        self._emit(job_id, JobEvent("started", {"status": "running"}))
        log.info(
            "job started",
            extra={
                "preset": meta.preset.name,
                "attempts": len(meta.attempts),
                "prompt_chars": len(meta.prompt),  # length only: INFO never carries prompt text
            },
        )

        free_ok = await self._pre_free(meta)
        try:
            if free_ok:
                await self._run_attempts(meta, only, cancel)
        finally:
            await self._post_free(meta)
            await self._maybe_restart(meta)
            self._finish(meta, cancel)

    async def _pre_free(self, meta: JobMeta) -> bool:
        """Unload Ollama, then free ComfyUI and verify. False = the job must not run."""
        if self._ollama is not None:
            await unload_ollama(self._ollama, self._settings.ollama_url)
        try:
            await self._backend.free()
        except VramNotReleased as exc:
            if self._settings.free_verify_mode == "warn":
                meta.warnings.append(
                    f"vram_not_released_before_job: {exc.detail or exc.user_message}"
                )
                self._store.save_meta(meta)
                log.warning("VRAM not released before job; continuing (FREE_VERIFY_MODE=warn)")
                return True
            self._fail_pending(meta, exc)
            return False
        except ImageGenError as exc:
            self._fail_pending(meta, exc)
            return False
        return True

    def _fail_pending(self, meta: JobMeta, exc: ImageGenError) -> None:
        for attempt in meta.attempts:
            if attempt.status in {"pending", "running"}:
                attempt.status = "failed"
                attempt.error_code = exc.code
                attempt.error = exc.user_message
                self._emit(
                    meta.id,
                    JobEvent(
                        "attempt_failed",
                        {"n": attempt.n, "code": exc.code, "message": exc.user_message},
                    ),
                )
        self._store.save_meta(meta)
        log.error("job could not start: %s (%s)", exc.code, exc.detail)

    async def _post_free(self, meta: JobMeta) -> None:
        try:
            await self._backend.free()
        except ImageGenError as exc:
            meta.warnings.append(f"post_job_free_failed: {exc.code}")
            self._store.save_meta(meta)
            log.warning("post-job free failed: %s (%s)", exc.code, exc.detail)

    async def _maybe_restart(self, meta: JobMeta) -> None:
        if self._settings.isolation != "restart" or self._restarter is None:
            return
        try:
            await self._restarter.restart()
        except ImageGenError as exc:
            meta.warnings.append(f"isolation_restart_failed: {exc.code}")
            self._store.save_meta(meta)
            log.warning("isolation restart failed: %s (%s)", exc.code, exc.detail)

    async def _run_attempts(
        self, meta: JobMeta, only: frozenset[int] | None, cancel: CancelToken
    ) -> None:
        todo = [a for a in meta.attempts if a.status == "pending" and (only is None or a.n in only)]
        for index, attempt in enumerate(todo):
            if cancel.cancelled:
                self._cancel_rest(meta, todo[index:])
                return
            if not await self._run_attempt(meta, attempt, cancel):
                self._cancel_rest(meta, todo[index + 1 :])
                return

    def _cancel_rest(self, meta: JobMeta, attempts: list[AttemptMeta]) -> None:
        for attempt in attempts:
            attempt.status = "cancelled"
        self._store.save_meta(meta)

    async def _run_attempt(self, meta: JobMeta, attempt: AttemptMeta, cancel: CancelToken) -> bool:
        """Returns False if the job was cancelled during this attempt."""
        n = attempt.n
        attempt.status = "running"
        attempt.error = attempt.error_code = None
        self._store.save_meta(meta)
        self._emit(meta.id, JobEvent("attempt_started", {"n": n, "seed": attempt.seed}))
        started = time.monotonic()

        def on_progress(ev: ProgressEvent) -> None:
            self._emit(
                meta.id,
                JobEvent("progress", {"attempt": n, "step": ev.step, "total": ev.total}),
            )

        def on_waiting(ev: WaitEvent) -> None:
            self._emit(
                meta.id,
                JobEvent("waiting_backend", {"attempt": n, "seconds_left": ev.seconds_left}),
            )

        params = EditParams(
            job_id=meta.id,
            attempt=n,
            preset_name=meta.preset.name,
            preset=meta.preset.to_preset(),
            negative=meta.negative,
            megapixels=meta.preset.megapixels,
            filename_prefix=f"image-gen/{meta.id}/a{n}",
            cancel=cancel,
            on_progress=on_progress,
            on_waiting=on_waiting,
            width=meta.width,
            height=meta.height,
        )
        try:
            if meta.mode == "t2i":
                png = await self._backend.generate(meta.prompt, params, attempt.seed)
            else:
                source_path, _ = self._store.resolve_file(meta.id, "source")
                # Rebuilt from the stored original for every attempt; never cached.
                working = await asyncio.to_thread(
                    lambda: make_working_copy(source_path.read_bytes(), meta.preset.megapixels)
                )
                png = await self._backend.edit(working, meta.prompt, params, attempt.seed)
            self._store.add_result(meta.id, n, png)
        except AttemptCancelled:
            attempt.status = "cancelled"
            attempt.duration_s = round(time.monotonic() - started, 2)
            self._store.save_meta(meta)
            return False
        except ImageGenError as exc:
            self._record_failure(meta, attempt, exc.code, exc.user_message, started)
            log.warning("attempt %d failed: %s (%s)", n, exc.code, exc.detail)
            return True
        except (OSError, JobNotFound, ValueError) as exc:
            self._record_failure(
                meta, attempt, "internal_error", "Could not prepare or save this attempt.", started
            )
            log.exception("attempt %d failed unexpectedly: %s", n, exc)
            return True
        attempt.status = "done"
        attempt.duration_s = round(time.monotonic() - started, 2)
        attempt.file, attempt.thumb = f"result-{n}.png", f"thumb-{n}.webp"
        self._store.save_meta(meta)
        self._emit(meta.id, JobEvent("attempt_done", {"n": n, "url": attempt_url(meta.id, n)}))
        return True

    def _record_failure(
        self, meta: JobMeta, attempt: AttemptMeta, code: str, message: str, started: float
    ) -> None:
        attempt.status = "failed"
        attempt.error_code = code
        attempt.error = message
        attempt.duration_s = round(time.monotonic() - started, 2)
        self._store.save_meta(meta)
        self._emit(
            meta.id, JobEvent("attempt_failed", {"n": attempt.n, "code": code, "message": message})
        )

    def _finish(self, meta: JobMeta, cancel: CancelToken) -> None:
        done = sum(1 for a in meta.attempts if a.status == "done")
        cancelled = cancel.cancelled or any(a.status == "cancelled" for a in meta.attempts)
        if cancelled:
            meta.status = "cancelled"
        elif done == len(meta.attempts):
            meta.status = "done"
        elif done == 0:
            meta.status = "failed"
        else:
            meta.status = "partial"
        meta.finished_at = utcnow()
        self._store.save_meta(meta)
        kind = {
            "cancelled": "job_cancelled",
            "failed": "job_failed",
        }.get(meta.status, "job_done")
        self._emit(meta.id, JobEvent(kind, {"status": meta.status}))
        log.info(
            "job finished",
            extra={"status": meta.status, "done": done, "attempts": len(meta.attempts)},
        )
