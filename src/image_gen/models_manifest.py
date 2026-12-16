"""The model-pack manifest (`models.json`): what ComfyUI needs and where it comes from."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Loader(_Strict):
    """The ComfyUI loader node + input whose option list names this file."""

    node: str
    input: str


class ModelFile(_Strict):
    id: str
    dest: str  # relative to ComfyUI's models/ dir, e.g. "unet/x.gguf"
    url: str
    size: int = Field(gt=0)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    sha256_source: str = ""
    optional: bool = False
    loader: Loader
    license: str = "unverified"

    @property
    def filename(self) -> str:
        return self.dest.rsplit("/", 1)[-1]


class GgufNode(_Strict):
    repo: str
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")


class Manifest(_Strict):
    schema_version: int
    comfyui_gguf: GgufNode
    files: tuple[ModelFile, ...]

    def required(self) -> tuple[ModelFile, ...]:
        return tuple(f for f in self.files if not f.optional)


def load_manifest(path: Path) -> Manifest:
    return Manifest.model_validate(json.loads(path.read_text(encoding="utf-8")))
