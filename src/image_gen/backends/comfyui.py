"""ComfyUI backend over HTTP only (no shared filesystem with ComfyUI).

One `edit()` attempt: foreign-queue guard -> upload source -> fresh workflow -> submit with a
unique `client_id` -> wait (history polling, WebSocket progress) -> read the result ONLY from
the file names ComfyUI reports for that prompt id -> fetch via `/view`.

`free()` is request + verify: ComfyUI's `/free` only sets a flag that the worker loop applies
later, so we poll `/system_stats` until torch-allocated VRAM is below the configured threshold
and fail loudly otherwise.

Attribution: the approach (upload/submit/poll/free sequence, ids-by-title patching) is adapted
from a NixOS ComfyUI deployment; unlike it, this backend sends a `client_id`, never clears the
shared queue and reads results over HTTP.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

import httpx

from image_gen.backends.base import CheckResult, EditParams, ProgressEvent, WaitEvent
from image_gen.backends.comfy_checks import run_checks
from image_gen.backends.workflow import (
    Workflow,
    build_t2i_workflow,
    build_workflow,
    find_node,
    template_sha256,
)
from image_gen.config import Settings
from image_gen.errors import (
    AttemptCancelled,
    BackendBusy,
    BackendError,
    BackendOOM,
    BackendTimeout,
    BackendUnavailable,
    ModelMissing,
    VramNotReleased,
)
from image_gen.models_manifest import Manifest

log = logging.getLogger("image_gen.comfyui")

POLL_INTERVAL_S = 1.0
FREE_POLL_INTERVAL_S = 0.5
MAX_POLL_FAILURES = 3
CANCEL_SETTLE_S = 10.0
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class WsConnection(Protocol):
    async def recv(self) -> str | bytes: ...

    async def close(self) -> None: ...


WsConnect = Callable[[str], Awaitable[WsConnection]]


async def default_ws_connect(url: str) -> WsConnection:
    from websockets.asyncio.client import connect

    return await connect(url, open_timeout=3)


def _unavailable(exc: Exception) -> BackendUnavailable:
    return BackendUnavailable(detail=f"{type(exc).__name__}: {exc}")


def _execution_error_text(entry: dict[str, Any]) -> str | None:
    status = entry.get("status", {})
    if status.get("status_str") != "error":
        return None
    for message in status.get("messages", []):
        if isinstance(message, list) and len(message) == 2 and message[0] == "execution_error":
            data = message[1] if isinstance(message[1], dict) else {}
            kind = data.get("exception_type", "")
            text = data.get("exception_message", "")
            return f"{kind}: {text}".strip(": ") or "execution error"
    return "execution error"


class ComfyUIBackend:
    name = "comfyui"
    model_label = "Qwen-Image-Edit-2511 Q4_K_M"

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient,
        manifest: Manifest,
        *,
        ws_connect: WsConnect | None = default_ws_connect,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        poll_interval_s: float = POLL_INTERVAL_S,
    ) -> None:
        self._settings = settings
        self._client = client
        self._manifest = manifest
        self._base = settings.comfy_url.rstrip("/")
        self._template: Path = settings.workflow_path
        self._t2i_template: Path = settings.t2i_workflow_path
        self._ws_connect = ws_connect
        self._sleep = sleep
        self._clock = clock
        self._poll = poll_interval_s
        self.comfy_version: str | None = None  # learned from check(); informational only

    @property
    def workflow_sha256(self) -> str:
        return template_sha256(self._template)

    # ------------------------------------------------------------------ check
    async def check(self) -> CheckResult:
        result = await run_checks(self._client, self._base, self._manifest)
        for item in result.items:
            if item.name == "comfyui_reachable":
                self.comfy_version = item.detail.removeprefix("ComfyUI ")
        return result

    # ------------------------------------------------------------------- free
    async def free(self) -> None:
        try:
            r = await self._client.post(
                f"{self._base}/free", json={"unload_models": True, "free_memory": True}
            )
            r.raise_for_status()
        except httpx.TransportError as exc:
            raise _unavailable(exc) from exc
        except httpx.HTTPStatusError as exc:
            raise BackendError(detail=f"/free answered {exc.response.status_code}") from exc

        threshold = self._settings.vram_released_max_mb
        deadline = self._clock() + self._settings.free_verify_timeout_s
        used: float | None = None
        while True:
            try:
                r = await self._client.get(f"{self._base}/system_stats")
                r.raise_for_status()
                used = self._torch_used_mb(r.json())
            except httpx.TransportError as exc:
                raise _unavailable(exc) from exc
            except (httpx.HTTPStatusError, ValueError) as exc:
                raise BackendError(detail=f"/system_stats unreadable: {exc}") from exc
            if used is not None and used <= threshold:
                return
            if self._clock() >= deadline:
                detail = (
                    "ComfyUI did not report torch VRAM usage (cannot verify the release)"
                    if used is None
                    else f"torch VRAM in use after /free: {used:.0f} MiB (limit {threshold})"
                )
                raise VramNotReleased(detail=detail)
            await self._sleep(FREE_POLL_INTERVAL_S)

    @staticmethod
    def _torch_used_mb(stats: dict[str, Any]) -> float | None:
        used = 0.0
        seen = False
        for dev in stats.get("devices", []):
            if not str(dev.get("type", "")).startswith("cuda"):
                continue
            total, free = dev.get("torch_vram_total"), dev.get("torch_vram_free")
            if isinstance(total, int | float) and isinstance(free, int | float):
                used += (total - free) / (1024 * 1024)
                seen = True
        return used if seen else None

    # ------------------------------------------------------------------- edit
    async def edit(self, image: bytes, prompt: str, params: EditParams, seed: int) -> bytes:
        await self._wait_for_idle_queue(params)
        source_name = await self._upload(image, f"{params.job_id}-source.png")
        preset = params.preset
        wf = build_workflow(
            source_filename=source_name,
            prompt=prompt,
            negative=params.negative,
            seed=seed,
            steps=preset.steps,
            cfg=preset.cfg,
            lora=preset.lora,
            shift=preset.shift,
            megapixels=params.megapixels,
            filename_prefix=params.filename_prefix,
            template=self._template,
        )
        return await self._run(wf, params)

    async def generate(self, prompt: str, params: EditParams, seed: int) -> bytes:
        await self._wait_for_idle_queue(params)
        preset = params.preset
        wf = build_t2i_workflow(
            prompt=prompt,
            negative=params.negative,
            seed=seed,
            steps=preset.steps,
            cfg=preset.cfg,
            lora=preset.lora,
            shift=preset.shift,
            width=params.width,
            height=params.height,
            filename_prefix=params.filename_prefix,
            template=self._t2i_template,
        )
        return await self._run(wf, params)

    # One submit/wait/read sequence, shared by edit and generate (each caller has
    # already waited for an idle queue and done its own preparation).
    async def _run(self, wf: Workflow, params: EditParams) -> bytes:
        client_id = f"image-gen-{uuid.uuid4().hex}"
        ws = await self._open_ws(client_id)
        pump: asyncio.Task[None] | None = None
        try:
            prompt_id = await self._submit(wf, client_id)
            if ws is not None:
                pump = asyncio.create_task(self._pump_progress(ws, prompt_id, params))
            entry = await self._wait_done(prompt_id, params)
        finally:
            if pump is not None:
                pump.cancel()
                await asyncio.gather(pump, return_exceptions=True)
            if ws is not None:
                await self._close_ws(ws)
        return await self._fetch_result(entry, wf, params)

    # --------------------------------------------------------------- internals
    async def _wait_for_idle_queue(self, params: EditParams) -> None:
        """Wait (cancellably) until ComfyUI has no foreign work; never submit into a busy queue."""
        deadline = self._clock() + self._settings.queue_wait_s
        waited = False
        while True:
            if params.cancel.cancelled:
                raise AttemptCancelled()
            try:
                r = await self._client.get(f"{self._base}/queue")
                r.raise_for_status()
                data = r.json()
            except httpx.TransportError as exc:
                raise _unavailable(exc) from exc
            except (httpx.HTTPStatusError, ValueError) as exc:
                raise BackendError(detail=f"/queue unreadable: {exc}") from exc
            if not data.get("queue_running") and not data.get("queue_pending"):
                if waited:
                    params.on_waiting(WaitEvent(params.attempt, 0))
                return
            left = deadline - self._clock()
            if left <= 0:
                raise BackendBusy()
            waited = True
            params.on_waiting(WaitEvent(params.attempt, math.ceil(left)))
            await self._sleep_or_cancel(params)

    async def _upload(self, image: bytes, name: str) -> str:
        try:
            r = await self._client.post(
                f"{self._base}/upload/image",
                files={"image": (name, image, "image/png")},
                data={"type": "input", "overwrite": "true"},
            )
            r.raise_for_status()
            body = r.json()
        except httpx.TransportError as exc:
            raise _unavailable(exc) from exc
        except (httpx.HTTPStatusError, ValueError) as exc:
            raise BackendError(detail=f"upload failed: {exc}") from exc
        stored = body.get("name", name)
        sub = body.get("subfolder") or ""
        return f"{sub}/{stored}" if sub else str(stored)

    async def _submit(self, wf: Workflow, client_id: str) -> str:
        try:
            r = await self._client.post(
                f"{self._base}/prompt", json={"prompt": wf, "client_id": client_id}
            )
        except httpx.TransportError as exc:
            raise _unavailable(exc) from exc
        if r.status_code == 400:
            text = r.text
            if "value_not_in_list" in text or "not in list" in text:
                raise ModelMissing(detail=text[:2000])
            raise BackendError(
                "ComfyUI rejected the workflow. See the server log for details.",
                detail=text[:2000],
            )
        if r.status_code != 200:
            raise BackendError(detail=f"/prompt answered {r.status_code}: {r.text[:500]}")
        prompt_id = r.json().get("prompt_id")
        if not isinstance(prompt_id, str) or not prompt_id:
            raise BackendError(detail="/prompt returned no prompt_id")
        return prompt_id

    async def _open_ws(self, client_id: str) -> WsConnection | None:
        if self._ws_connect is None:
            return None
        url = self._base.replace("http", "ws", 1) + f"/ws?clientId={client_id}"
        try:
            return await self._ws_connect(url)
        except Exception as exc:
            log.warning("progress websocket unavailable, falling back to polling: %s", exc)
            return None

    @staticmethod
    async def _close_ws(ws: WsConnection) -> None:
        try:
            await ws.close()
        except Exception as exc:
            log.debug("closing websocket failed: %s", exc)

    @staticmethod
    async def _pump_progress(ws: WsConnection, prompt_id: str, params: EditParams) -> None:
        while True:
            try:
                raw = await ws.recv()
            except Exception as exc:
                log.debug("progress websocket ended: %s", exc)
                return
            if not isinstance(raw, str):
                continue  # binary frames are preview images
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            data = msg.get("data", {}) if isinstance(msg, dict) else {}
            if msg.get("type") == "progress" and data.get("prompt_id", prompt_id) == prompt_id:
                params.on_progress(
                    ProgressEvent(params.attempt, int(data["value"]), int(data["max"]))
                )

    async def _wait_done(self, prompt_id: str, params: EditParams) -> dict[str, Any]:
        deadline = self._clock() + params.preset.timeout_s
        failures = 0
        while True:
            if params.cancel.cancelled:
                await self._cancel_prompt(prompt_id)
                raise AttemptCancelled()
            try:
                r = await self._client.get(f"{self._base}/history/{prompt_id}")
                r.raise_for_status()
                history = r.json()
                failures = 0
            except (httpx.TransportError, httpx.HTTPStatusError, ValueError) as exc:
                failures += 1
                if failures >= MAX_POLL_FAILURES:
                    raise _unavailable(exc) from exc
                history = {}
            entry = history.get(prompt_id) if isinstance(history, dict) else None
            if entry:
                error_text = _execution_error_text(entry)
                if error_text is not None:
                    lowered = error_text.lower()
                    if "out of memory" in lowered or "outofmemory" in lowered:
                        raise BackendOOM(detail=error_text)
                    raise BackendError(
                        "ComfyUI failed while generating this image.", detail=error_text
                    )
                if entry.get("status", {}).get("completed"):
                    return dict(entry)
            if self._clock() >= deadline:
                await self._cancel_prompt(prompt_id)
                raise BackendTimeout()
            await self._sleep_or_cancel(params)

    async def _sleep_or_cancel(self, params: EditParams) -> None:
        sleeper = asyncio.ensure_future(self._sleep(self._poll))
        waiter = asyncio.ensure_future(params.cancel.wait())
        try:
            await asyncio.wait({sleeper, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (sleeper, waiter):
                task.cancel()
            await asyncio.gather(sleeper, waiter, return_exceptions=True)

    async def _cancel_prompt(self, prompt_id: str) -> None:
        """Stop OUR prompt only. Never `{"clear": true}`: that would kill other clients' jobs."""
        for path, body in (
            ("/interrupt", {"prompt_id": prompt_id}),
            ("/queue", {"delete": [prompt_id]}),
        ):
            try:
                await self._client.post(f"{self._base}{path}", json=body)
            except httpx.TransportError as exc:
                log.warning("cancel request %s failed: %s", path, exc)
                return
        deadline = self._clock() + CANCEL_SETTLE_S
        while self._clock() < deadline:  # let ComfyUI drop it so the next attempt starts idle
            try:
                r = await self._client.get(f"{self._base}/queue")
                data = r.json()
            except (httpx.TransportError, ValueError):
                return
            ids = [
                item[1]
                for key in ("queue_running", "queue_pending")
                for item in data.get(key, [])
                if isinstance(item, list) and len(item) > 1
            ]
            if prompt_id not in ids:
                return
            await self._sleep(0.5)

    async def _fetch_result(self, entry: dict[str, Any], wf: Workflow, params: EditParams) -> bytes:
        save_node = find_node(wf, "Save")
        images = entry.get("outputs", {}).get(save_node, {}).get("images", [])
        chosen: dict[str, str] | None = None
        for image in images:
            sub = image.get("subfolder", "")
            full = f"{sub}/{image.get('filename', '')}" if sub else str(image.get("filename", ""))
            if image.get("type", "output") == "output" and full.startswith(params.filename_prefix):
                chosen = image
                break
        if chosen is None:
            raise BackendError(
                "ComfyUI did not report a result file for this attempt.",
                detail=f"expected prefix {params.filename_prefix!r}, got {images!r}",
            )
        try:
            r = await self._client.get(
                f"{self._base}/view",
                params={
                    "filename": chosen["filename"],
                    "subfolder": chosen.get("subfolder", ""),
                    "type": "output",
                },
            )
            r.raise_for_status()
        except httpx.TransportError as exc:
            raise _unavailable(exc) from exc
        except httpx.HTTPStatusError as exc:
            raise BackendError(detail=f"/view answered {exc.response.status_code}") from exc
        if not r.content.startswith(PNG_MAGIC):
            raise BackendError("ComfyUI returned something that is not a PNG image.")
        return r.content

    async def aclose(self) -> None:
        return None
