"""Speed presets: data in `presets.yaml`, validated strictly (unknown keys are refused)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LoraSpec(_Strict):
    name: str = Field(min_length=1)
    strength: float = 1.0


class Measured(_Strict):
    seconds_cold: float | None = None
    seconds_warm: float | None = None
    peak_vram_mb: int | None = None
    comfy_version: str | None = None
    date: str | None = None


class T2ISpec(_Strict):
    """The text-to-image variant of a preset: the edit Lightning LoRA does not work on the
    base Qwen model, so generation from text carries its own steps/CFG/LoRA."""

    steps: int = Field(ge=1, le=200)
    cfg: float = Field(gt=0)
    shift: float = 3.1
    lora: LoraSpec | None = None
    timeout_s: int = Field(ge=1)
    negative_effective: bool = False
    measured: Measured | None = None  # shown on the start page in text-to-image mode


class PresetSpec(_Strict):
    label: str
    steps: int = Field(ge=1, le=200)
    cfg: float = Field(gt=0)
    shift: float = 3.1
    lora: LoraSpec | None = None
    timeout_s: int = Field(ge=1)
    negative_effective: bool = False
    verified: bool = False
    measured: Measured | None = None
    notes: str = ""
    t2i: T2ISpec | None = None

    @model_validator(mode="after")
    def _verified_needs_measurement(self) -> PresetSpec:
        if self.verified and (self.measured is None or self.measured.seconds_warm is None):
            raise ValueError("a verified preset must carry a `measured` block")
        return self


class PresetFile(_Strict):
    default: str
    presets: dict[str, PresetSpec]

    @model_validator(mode="after")
    def _default_exists(self) -> PresetFile:
        if self.default not in self.presets:
            raise ValueError(f"default preset {self.default!r} is not defined")
        return self


def load_presets(path: Path) -> PresetFile:
    """Read and validate the presets file. Re-read on every call: no module-level cache."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return PresetFile.model_validate(raw)
