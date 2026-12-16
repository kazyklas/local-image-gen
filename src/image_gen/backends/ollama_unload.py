"""Ask Ollama to unload models before/after a job (it may hold VRAM for LLMs)."""

from __future__ import annotations

import logging

import httpx

log = logging.getLogger("image_gen.ollama")


async def unload_ollama(client: httpx.AsyncClient, ollama_url: str | None) -> list[str]:
    """Unload every loaded model; returns their names. Empty URL = no-op.

    Ollama is optional: any error is logged as a warning and never fails the job.
    """
    if not ollama_url:
        return []
    base = ollama_url.rstrip("/")
    unloaded: list[str] = []
    try:
        r = await client.get(f"{base}/api/ps", timeout=5.0)
        r.raise_for_status()
        names = [str(m["name"]) for m in r.json().get("models", []) if "name" in m]
        for name in names:
            resp = await client.post(
                f"{base}/api/generate", json={"model": name, "keep_alive": 0}, timeout=15.0
            )
            resp.raise_for_status()
            unloaded.append(name)
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        log.warning("could not unload Ollama models: %s", exc)
    return unloaded
