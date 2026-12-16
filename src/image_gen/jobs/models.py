"""Job data model. `JobMeta` is exactly what is written to `meta.json` (schema_version 1)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from image_gen.presets import LoraSpec, PresetSpec

JobStatus = Literal["queued", "running", "done", "partial", "failed", "cancelled", "interrupted"]
AttemptStatus = Literal["pending", "running", "done", "failed", "cancelled", "interrupted"]

FINISHED_STATUSES: frozenset[str] = frozenset(
    {"done", "partial", "failed", "cancelled", "interrupted"}
)
ACTIVE_STATUSES: frozenset[str] = frozenset({"queued", "running"})
MAX_ATTEMPTS = 5

JobMode = Literal["edit", "t2i"]

# The aspect ratios Qwen-Image was trained on (ComfyUI template values); generation from
# text picks one of these instead of a megapixel count, so the latent matches the model.
# A tuple, not a dict: jobs/ must not carry module-level mutable state.
ASPECT_RATIOS: tuple[tuple[str, tuple[int, int]], ...] = (
    ("1:1", (1328, 1328)),
    ("16:9", (1664, 928)),
    ("9:16", (928, 1664)),
    ("4:3", (1472, 1104)),
    ("3:4", (1104, 1472)),
    ("3:2", (1584, 1056)),
    ("2:3", (1056, 1584)),
)


def aspect_ratio(key: str) -> tuple[int, int] | None:
    """Latent size for an aspect key, or None when the key is unknown."""
    return dict(ASPECT_RATIOS).get(key)


def utcnow() -> datetime:
    return datetime.now(UTC)


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", validate_assignment=True)


class PresetSnapshot(_Model):
    """The preset as resolved at submit time, so a result can be recreated later."""

    name: str
    steps: int
    cfg: float
    lora: LoraSpec | None
    shift: float
    megapixels: float
    timeout_s: int
    negative_effective: bool = False
    verified: bool = False

    @classmethod
    def of(cls, name: str, preset: PresetSpec, megapixels: float) -> PresetSnapshot:
        return cls(
            name=name,
            steps=preset.steps,
            cfg=preset.cfg,
            lora=preset.lora,
            shift=preset.shift,
            megapixels=megapixels,
            timeout_s=preset.timeout_s,
            negative_effective=preset.negative_effective,
            verified=preset.verified,
        )

    def to_preset(self) -> PresetSpec:
        return PresetSpec(
            label=self.name,
            steps=self.steps,
            cfg=self.cfg,
            shift=self.shift,
            lora=self.lora,
            timeout_s=self.timeout_s,
            negative_effective=self.negative_effective,
            verified=False,
        )


class ParentRef(_Model):
    job_id: str
    result_n: int


class AttemptMeta(_Model):
    n: int
    seed: int
    status: AttemptStatus = "pending"
    duration_s: float | None = None
    error_code: str | None = None
    error: str | None = None
    file: str | None = None
    thumb: str | None = None


class SourceMeta(_Model):
    file: str  # e.g. "source.jpg"
    mime: str
    bytes: int
    width: int
    height: int
    working_width: int
    working_height: int


class JobSpec(_Model):
    """What the user asked for (validated by the API layer before it gets here)."""

    prompt: str = Field(min_length=1)
    negative: str | None = None
    preset: PresetSnapshot
    base_seed: int = Field(ge=0, lt=2**63)
    attempts_requested: int = Field(ge=1, le=MAX_ATTEMPTS)
    parent: ParentRef | None = None
    mode: JobMode = "edit"
    width: int = 0  # text-to-image latent size; 0 for edit jobs
    height: int = 0


class JobMeta(_Model):
    schema_version: int = 1
    id: str
    app_version: str
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    status: JobStatus = "queued"
    backend: str
    model: str
    comfy_version: str | None = None
    prompt: str
    negative: str | None = None
    preset: PresetSnapshot
    base_seed: int
    attempts_requested: int
    attempts: list[AttemptMeta]
    source: SourceMeta | None = None  # None for jobs generated from text
    mode: JobMode = "edit"
    width: int = 0
    height: int = 0
    workflow_sha256: str | None = None
    parent: ParentRef | None = None
    warnings: list[str] = Field(default_factory=list)

    def result_count(self) -> int:
        return sum(1 for a in self.attempts if a.status == "done")

    def attempt(self, n: int) -> AttemptMeta:
        for a in self.attempts:
            if a.n == n:
                return a
        raise KeyError(n)

    def settings(self) -> dict[str, object]:
        """Everything the form needs to 'reuse settings'."""
        return {
            "prompt": self.prompt,
            "negative": self.negative,
            "speed": self.preset.name,
            "attempts": self.attempts_requested,
            "seed": self.base_seed,
            "megapixels": self.preset.megapixels,
            "mode": self.mode,
            "width": self.width,
            "height": self.height,
        }
