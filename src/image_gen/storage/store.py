"""Plain-file job storage: `/data/jobs/<id>/…` plus a `meta.json` sidecar. No database.

Safety rules: every path is derived from a validated id and a whitelist of file stems,
and the resolved path must stay inside the jobs directory. Client file names are never used.
The only in-memory state is the sorted list of job ids (rebuilt from disk at start);
metadata is always read from disk.
"""

from __future__ import annotations

import bisect
import contextlib
import json
import logging
import os
import re
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from image_gen.errors import InvalidInput, JobNotFound
from image_gen.jobs.models import (
    ACTIVE_STATUSES,
    MAX_ATTEMPTS,
    AttemptMeta,
    JobMeta,
    JobSpec,
    SourceMeta,
    utcnow,
)
from image_gen.storage.ids import is_valid_job_id, new_job_id
from image_gen.storage.images import ValidatedImage, make_thumb

log = logging.getLogger("image_gen.store")

_STEM_RE = re.compile(r"(source|thumb-source|result-[1-5]|thumb-[1-5])")


@dataclass(frozen=True)
class DiskUsage:
    jobs_bytes: int
    free_bytes: int
    total_bytes: int


@dataclass
class LoadReport:
    jobs: list[JobMeta] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    """Write `data` to `path` via temp file + fsync + rename (readers never see a partial file)."""
    tmp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(path.parent)


class JobStore:
    def __init__(
        self, data_dir: Path, version: str, clock: Callable[[], datetime] = utcnow
    ) -> None:
        self.jobs_dir = data_dir / "jobs"
        # An unwritable data dir must not crash startup: /readyz reports `data_not_writable`.
        with contextlib.suppress(OSError):
            self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._root = self.jobs_dir.resolve()
        self._version = version
        self._clock = clock
        self._ids: list[str] = []

    # ------------------------------------------------------------------ paths
    def job_dir(self, job_id: str) -> Path:
        if not is_valid_job_id(job_id):
            raise JobNotFound()
        path = self.jobs_dir / job_id
        if not path.is_dir() or not path.resolve().is_relative_to(self._root):
            raise JobNotFound()
        return path

    def resolve_file(self, job_id: str, stem: str) -> tuple[Path, str]:
        """Map a whitelisted stem (`source`, `result-2`, `thumb-1`, ...) to (path, mime)."""
        if not _STEM_RE.fullmatch(stem):
            raise JobNotFound()
        meta = self.get(job_id)
        if stem == "source":
            if meta.source is None:  # generated from text: there is no source file
                raise JobNotFound()
            name, mime = meta.source.file, meta.source.mime
        elif stem.startswith("thumb-"):
            name, mime = f"{stem}.webp", "image/webp"
        else:
            name, mime = f"{stem}.png", "image/png"
        path = self.job_dir(job_id) / name
        if not path.is_file() or not path.resolve().is_relative_to(self._root):
            raise JobNotFound()
        return path, mime

    # ----------------------------------------------------------------- create
    def create(
        self,
        *,
        spec: JobSpec,
        source: ValidatedImage | None,
        working: bytes | None,
        working_size: tuple[int, int] | None,
        backend: str,
        model: str,
    ) -> JobMeta:
        job_id = new_job_id()
        directory = self.jobs_dir / job_id
        directory.mkdir(parents=True, exist_ok=False)
        source_meta: SourceMeta | None = None
        if source is not None and working is not None and working_size is not None:
            source_name = f"source.{source.ext}"
            atomic_write(directory / source_name, source.data)
            atomic_write(directory / "thumb-source.webp", make_thumb(working))
            source_meta = SourceMeta(
                file=source_name,
                mime=source.mime,
                bytes=len(source.data),
                width=source.width,
                height=source.height,
                working_width=working_size[0],
                working_height=working_size[1],
            )
        meta = JobMeta(
            id=job_id,
            app_version=self._version,
            created_at=self._clock(),
            backend=backend,
            model=model,
            prompt=spec.prompt,
            negative=spec.negative,
            preset=spec.preset,
            base_seed=spec.base_seed,
            attempts_requested=spec.attempts_requested,
            attempts=[
                AttemptMeta(n=i + 1, seed=spec.base_seed + i)
                for i in range(spec.attempts_requested)
            ],
            source=source_meta,
            mode=spec.mode,
            width=spec.width,
            height=spec.height,
            parent=spec.parent,
        )
        self.save_meta(meta)
        bisect.insort(self._ids, job_id)
        return meta

    # ------------------------------------------------------------------ write
    def save_meta(self, meta: JobMeta) -> None:
        directory = self.jobs_dir / meta.id
        payload = meta.model_dump_json(indent=2).encode("utf-8")
        atomic_write(directory / "meta.json", payload)

    def add_result(self, job_id: str, n: int, png: bytes) -> None:
        if not 1 <= n <= MAX_ATTEMPTS:
            raise InvalidInput(f"Result number must be 1..{MAX_ATTEMPTS}.")
        directory = self.job_dir(job_id)
        atomic_write(directory / f"result-{n}.png", png)
        atomic_write(directory / f"thumb-{n}.webp", make_thumb(png))

    # ------------------------------------------------------------------- read
    def _read_meta(self, job_id: str) -> JobMeta:
        path = self.job_dir(job_id) / "meta.json"
        try:
            return JobMeta.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, ValidationError) as exc:
            raise JobNotFound(detail=f"unreadable meta.json: {exc}") from exc

    def get(self, job_id: str) -> JobMeta:
        return self._read_meta(job_id)

    def load_all(self) -> LoadReport:
        """Rebuild the id index from disk; unfinished jobs become `interrupted`."""
        report = LoadReport()
        self._ids = []
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        for entry in sorted(self.jobs_dir.iterdir()):
            if not entry.is_dir() or not is_valid_job_id(entry.name):
                continue
            try:
                meta = self._read_meta(entry.name)
            except JobNotFound as exc:
                reason = exc.detail or "meta.json missing"
                report.problems.append(f"{entry.name}: {reason}")
                log.warning(
                    "skipping job directory", extra={"job_dir": entry.name, "reason": reason}
                )
                continue
            if meta.status in ACTIVE_STATUSES:
                meta.status = "interrupted"
                meta.finished_at = meta.finished_at or self._clock()
                for attempt in meta.attempts:
                    if attempt.status in {"pending", "running"}:
                        attempt.status = "interrupted"
                self.save_meta(meta)
            self._ids.append(entry.name)
            report.jobs.append(meta)
        report.jobs.sort(key=lambda m: m.id, reverse=True)
        return report

    def list(self, *, offset: int, limit: int) -> tuple[list[JobMeta], int]:
        ids = sorted(self._ids, reverse=True)
        page: list[JobMeta] = []
        for job_id in ids[offset : offset + limit]:
            try:
                page.append(self._read_meta(job_id))
            except JobNotFound:
                log.warning("job vanished from disk", extra={"job_dir": job_id})
        return page, len(ids)

    # ----------------------------------------------------------------- delete
    def delete(self, job_id: str) -> None:
        directory = self.job_dir(job_id)
        shutil.rmtree(directory)
        if job_id in self._ids:
            self._ids.remove(job_id)

    def delete_older_than(self, days: int) -> int:
        cutoff = self._clock() - timedelta(days=days)
        removed = 0
        for job_id in list(self._ids):
            try:
                meta = self._read_meta(job_id)
            except JobNotFound:
                continue
            if meta.status in ACTIVE_STATUSES or meta.created_at >= cutoff:
                continue
            self.delete(job_id)
            removed += 1
        return removed

    def disk_usage(self) -> DiskUsage:
        used = 0
        for path in self.jobs_dir.rglob("*"):
            if path.is_file() and not path.is_symlink():
                used += path.stat().st_size
        usage = shutil.disk_usage(self.jobs_dir if self.jobs_dir.exists() else self.jobs_dir.parent)
        return DiskUsage(jobs_bytes=used, free_bytes=usage.free, total_bytes=usage.total)
