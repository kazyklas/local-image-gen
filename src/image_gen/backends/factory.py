"""Backend construction from settings."""

from __future__ import annotations

import httpx

from image_gen.backends.base import Backend
from image_gen.backends.comfyui import ComfyUIBackend
from image_gen.backends.mock import MockBackend
from image_gen.config import Settings
from image_gen.models_manifest import load_manifest


def build_backend(settings: Settings, client: httpx.AsyncClient) -> Backend:
    if settings.backend == "mock":
        return MockBackend()
    return ComfyUIBackend(settings, client, load_manifest(settings.models_manifest_path))
