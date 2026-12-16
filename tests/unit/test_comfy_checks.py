from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from image_gen.backends.base import CheckResult
from image_gen.backends.comfy_checks import run_checks
from image_gen.models_manifest import Manifest, load_manifest

MANIFEST = load_manifest(Path(__file__).resolve().parents[2] / "models.json")
REQUIRED_FILES = {f.filename for f in MANIFEST.required()}


def object_info(node: str, field: str, options: list[str]) -> dict[str, Any]:
    return {node: {"input": {"required": {field: [options]}}}}


def good_handler(
    *,
    devices: list[dict[str, Any]] | None = None,
    missing_nodes: frozenset[str] = frozenset(),
    missing_files: frozenset[str] = frozenset(),
) -> Callable[[httpx.Request], httpx.Response]:
    gpu = [{"name": "RTX", "type": "cuda", "vram_total": 16 * 1024**3}]
    stats = {
        "system": {"comfyui_version": "0.45.2"},
        "devices": gpu if devices is None else devices,
    }
    by_node: dict[str, tuple[str, list[str]]] = {}
    for f in MANIFEST.files:
        if f.filename in missing_files:
            by_node.setdefault(f.loader.node, (f.loader.input, []))
            continue
        _field, opts = by_node.setdefault(f.loader.node, (f.loader.input, []))
        opts.append(f.filename)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json=stats)
        if path.startswith("/object_info/"):
            node = path.rsplit("/", 1)[-1]
            if node in missing_nodes:
                return httpx.Response(200, json={})
            if node in by_node:
                field, opts = by_node[node]
                return httpx.Response(200, json=object_info(node, field, opts))
            return httpx.Response(200, json={node: {"input": {"required": {}}}})
        return httpx.Response(404)

    return handler


async def run(
    handler: Callable[[httpx.Request], httpx.Response], manifest: Manifest = MANIFEST
) -> CheckResult:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await run_checks(client, "http://comfy:8188", manifest)


def failed(result: Any) -> set[str]:
    return {i.name for i in result.items if not i.ok}


async def test_all_good() -> None:
    result = await run(good_handler())
    assert result.ok
    names = {i.name for i in result.items}
    assert {"comfyui_reachable", "gpu_visible", "node:UnetLoaderGGUF"} <= names
    assert failed(result) == set()


async def test_unreachable() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    result = await run(boom)
    assert not result.ok
    assert [i.name for i in result.items] == ["comfyui_unreachable"]
    assert "ConnectError" in result.items[0].detail


async def test_http_error_status_counts_as_unreachable() -> None:
    result = await run(lambda request: httpx.Response(502))
    assert failed(result) == {"comfyui_unreachable"}


async def test_no_gpu() -> None:
    result = await run(good_handler(devices=[{"name": "cpu", "type": "cpu"}]))
    assert not result.ok
    assert failed(result) == {"gpu_not_visible"}


@pytest.mark.parametrize("node", ["UnetLoaderGGUF", "TextEncodeQwenImageEditPlus"])
async def test_missing_required_node(node: str) -> None:
    result = await run(good_handler(missing_nodes=frozenset({node})))
    assert not result.ok
    assert f"node_missing:{node}" in failed(result)


@pytest.mark.parametrize("filename", sorted(REQUIRED_FILES))
async def test_missing_required_model_names_the_file(filename: str) -> None:
    result = await run(good_handler(missing_files=frozenset({filename})))
    assert not result.ok
    assert f"model_missing:{filename}" in failed(result)
    item = next(i for i in result.items if i.name == f"model_missing:{filename}")
    assert "make models" in item.detail


async def test_missing_optional_model_is_only_a_warning() -> None:
    optional = next(f for f in MANIFEST.files if f.optional)
    result = await run(good_handler(missing_files=frozenset({optional.filename})))
    assert result.ok
    item = next(i for i in result.items if i.name == f"model_missing:{optional.filename}")
    assert item.severity == "warning"


async def test_model_in_subfolder_is_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        base = good_handler()(request)
        if request.url.path == "/object_info/VAELoader":
            return httpx.Response(
                200, json=object_info("VAELoader", "vae_name", ["sub/qwen_image_vae.safetensors"])
            )
        return base

    result = await run(handler)
    assert "model:qwen_image_vae.safetensors" in {i.name for i in result.items if i.ok}
