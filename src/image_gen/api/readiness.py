"""Readiness = backend checks + local checks. Never green if generation would fail."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from image_gen.backends.base import Backend, CheckItem
from image_gen.models_manifest import Manifest

CACHE_TTL_S = 5.0  # protects ComfyUI from poll storms; this is health state, not result caching
OPTIONAL_MODEL_PREFIX = "model_missing:"  # check-item name of an absent optional model (warning)


def check_data_dir(path: Path) -> CheckItem:
    """Write + delete probe: `/data` must be writable for history to work."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".probe-", dir=path)
        os.close(fd)
        os.unlink(name)
    except OSError as exc:
        return CheckItem("data_not_writable", False, f"{path}: {exc}", "error")
    return CheckItem("data_writable", True, str(path), "error")


def check_disk(path: Path, min_free_gb: float) -> CheckItem:
    try:
        free = shutil.disk_usage(path).free
    except OSError as exc:
        return CheckItem("low_disk", False, f"cannot read disk usage: {exc}", "warning")
    free_gb = free / 1024**3
    if free_gb < min_free_gb:
        return CheckItem(
            "low_disk", False, f"{free_gb:.1f} GiB free (< {min_free_gb:g})", "warning"
        )
    return CheckItem("disk_free", True, f"{free_gb:.1f} GiB free", "warning")


@dataclass(frozen=True)
class ReadinessReport:
    items: tuple[CheckItem, ...]

    @property
    def ready(self) -> bool:
        return all(i.ok for i in self.items if i.severity == "error")

    @property
    def reasons(self) -> list[str]:
        return [i.name for i in self.items if not i.ok and i.severity == "error"]

    @property
    def warnings(self) -> list[str]:
        return [i.name for i in self.items if not i.ok and i.severity == "warning"]

    @property
    def banner_warnings(self) -> list[CheckItem]:
        """Warnings worth a banner on every page. A missing OPTIONAL model (`model_missing:`) is
        not: for most installs it is permanent, so it stays visible in `/readyz` only."""
        return [
            i
            for i in self.items
            if not i.ok and i.severity == "warning" and not i.name.startswith(OPTIONAL_MODEL_PREFIX)
        ]

    def to_json(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "reasons": self.reasons,
            "warnings": self.warnings,
            "checks": [
                {"name": i.name, "ok": i.ok, "severity": i.severity, "detail": i.detail}
                for i in self.items
            ],
        }


class Readiness:
    def __init__(
        self,
        backend: Backend,
        data_dir: Path,
        min_free_disk_gb: float,
        clock: Callable[[], float] = time.monotonic,
        ttl_s: float = CACHE_TTL_S,
    ) -> None:
        self._backend = backend
        self._data_dir = data_dir
        self._min_free = min_free_disk_gb
        self._clock = clock
        self._ttl = ttl_s
        self._cached: tuple[float, ReadinessReport] | None = None
        self._lock = asyncio.Lock()

    async def evaluate(self) -> ReadinessReport:
        async with self._lock:
            now = self._clock()
            if self._cached is not None and now - self._cached[0] < self._ttl:
                return self._cached[1]
            result = await self._backend.check()
            items = [
                *result.items,
                check_data_dir(self._data_dir),
                check_disk(self._data_dir, self._min_free),
            ]
            report = ReadinessReport(tuple(items))
            self._cached = (now, report)
            return report


T2I_UNET_ID = "unet-t2i"  # the models.json entry with the text-to-image UNet


def t2i_model_files(manifest: Manifest, lora_name: str | None) -> list[str]:
    """The model files a text-to-image job needs: the t2i UNet plus the preset's t2i LoRA
    (`None` for presets without one, e.g. `quality`)."""
    files: list[str] = []
    unet = next((f for f in manifest.files if f.id == T2I_UNET_ID), None)
    if unet is not None:
        files.append(unet.filename)
    if lora_name:
        files.append(lora_name)
    return files


def missing_model_files(report: ReadinessReport, needed: Iterable[str]) -> list[str]:
    """Files from `needed` that the report positively reports as missing. A file the report
    says nothing about (the mock backend has no model items) counts as present: only a known
    miss blocks."""
    known: dict[str, bool] = {}
    for item in report.items:
        kind, _, name = item.name.partition(":")
        if kind == "model":
            known[name] = item.ok
        elif kind == "model_missing":
            known[name] = False
    return [name for name in needed if known.get(name) is False]
