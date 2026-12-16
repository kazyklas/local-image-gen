"""Readiness checks for ComfyUI, done over HTTP only (works with an external ComfyUI).

Checks: reachable (`/system_stats`), GPU device present, required nodes registered
(`/object_info/<node>`) and required model files visible in the loader nodes' option lists.
"""

from __future__ import annotations

from typing import Any, Literal

import httpx

from image_gen.backends.base import CheckItem, CheckResult
from image_gen.models_manifest import Manifest

REQUIRED_NODES = ("UnetLoaderGGUF", "TextEncodeQwenImageEditPlus")
CHECK_TIMEOUT_S = 5.0


async def _get_json(client: httpx.AsyncClient, url: str) -> Any:
    r = await client.get(url, timeout=CHECK_TIMEOUT_S)
    r.raise_for_status()
    return r.json()


def _gpu_item(stats: dict[str, Any]) -> CheckItem:
    devices = [d for d in stats.get("devices", []) if str(d.get("type", "")).startswith("cuda")]
    if not devices:
        return CheckItem("gpu_not_visible", False, "ComfyUI reports no CUDA device", "error")
    d = devices[0]
    total_gb = float(d.get("vram_total", 0)) / 1024**3
    return CheckItem("gpu_visible", True, f"{d.get('name', 'cuda')} ({total_gb:.1f} GiB)", "error")


def _options(info: dict[str, Any], node: str, field: str) -> list[str] | None:
    try:
        spec = info[node]["input"]["required"][field]
        options = spec[0]
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(options, list):
        return None
    return [str(o) for o in options]


async def run_checks(client: httpx.AsyncClient, base_url: str, manifest: Manifest) -> CheckResult:
    base = base_url.rstrip("/")
    try:
        stats = await _get_json(client, f"{base}/system_stats")
    except (httpx.HTTPError, ValueError) as exc:
        detail = f"{type(exc).__name__}: {exc}"
        return CheckResult.from_items([CheckItem("comfyui_unreachable", False, detail, "error")])

    items: list[CheckItem] = [
        CheckItem(
            "comfyui_reachable",
            True,
            f"ComfyUI {stats.get('system', {}).get('comfyui_version', '?')}",
        ),
        _gpu_item(stats),
    ]

    node_info: dict[str, dict[str, Any]] = {}
    nodes = set(REQUIRED_NODES) | {f.loader.node for f in manifest.files}
    for node in sorted(nodes):
        try:
            info = await _get_json(client, f"{base}/object_info/{node}")
        except (httpx.HTTPError, ValueError) as exc:
            info = {}
            if node in REQUIRED_NODES:
                items.append(
                    CheckItem(f"node_missing:{node}", False, f"query failed: {exc}", "error")
                )
                continue
        node_info[node] = info if isinstance(info, dict) else {}
        if node in REQUIRED_NODES:
            if node in node_info[node]:
                items.append(CheckItem(f"node:{node}", True, "registered", "error"))
            else:
                items.append(
                    CheckItem(
                        f"node_missing:{node}",
                        False,
                        f"node {node} is not registered in ComfyUI (custom node missing?)",
                        "error",
                    )
                )

    for f in manifest.files:
        severity: Literal["error", "warning"] = "warning" if f.optional else "error"
        options = _options(node_info.get(f.loader.node, {}), f.loader.node, f.loader.input)
        if options is None:
            items.append(
                CheckItem(
                    f"model_missing:{f.filename}",
                    False,
                    f"cannot verify: loader {f.loader.node}.{f.loader.input} is unavailable",
                    severity,
                )
            )
        elif any(o == f.filename or o.endswith("/" + f.filename) for o in options):
            items.append(CheckItem(f"model:{f.filename}", True, "present", severity))
        else:
            hint = "optional model pack" if f.optional else "run `make models`"
            items.append(
                CheckItem(
                    f"model_missing:{f.filename}", False, f"not found in ComfyUI ({hint})", severity
                )
            )
    return CheckResult.from_items(items)
