"""In-process fake of ComfyUI for tests (HTTP via `httpx.MockTransport`, WS via `FakeWs`).

It models the behaviours that matter for clean-context testing:
* `/free` is **asynchronous**: it only sets a flag; VRAM drops after `free_delay_polls`
  further `/system_stats` reads (or never, with `free_never_applies`).
* `/queue` can contain foreign items; they disappear after `foreign_polls` reads.
* every request is recorded (method, path, body) so tests can inspect exact payloads.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from image_gen.backends.mock import render_mock_image
from image_gen.models_manifest import Manifest

LOADED_MB = 14_000


@dataclass
class Recorded:
    method: str
    path: str
    query: dict[str, str]
    json: Any = None
    form: dict[str, str] = field(default_factory=dict)
    upload_name: str | None = None
    upload_bytes: bytes | None = None


class FakeWs:
    def __init__(self, fake: ComfyFake, client_id: str) -> None:
        self.fake = fake
        self.client_id = client_id
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.closed = False

    async def recv(self) -> str:
        return await self.queue.get()

    async def close(self) -> None:
        self.closed = True


class ComfyFake:
    def __init__(
        self,
        manifest: Manifest,
        *,
        free_delay_polls: int = 2,
        free_never_applies: bool = False,
        run_polls: int = 2,
        foreign_polls: int = 0,
        steps: int = 4,
    ) -> None:
        self.manifest = manifest
        self.free_delay_polls = free_delay_polls
        self.free_never_applies = free_never_applies
        self.run_polls = run_polls
        self.foreign_polls = foreign_polls  # >0: a foreign item sits in /queue for N reads
        self.steps = steps
        # behaviour switches
        self.fail_with: str | None = None  # "oom" | "error"
        self.hang = False  # prompts never complete
        self.down = False  # every request raises ConnectError
        self.no_gpu = False
        self.missing_nodes: set[str] = set()
        self.missing_files: set[str] = set()
        self.stale_output_first = False  # history lists a stale file from another job first
        self.output_bytes_override: bytes | None = None
        # state
        self.vram_mb = 200
        self.free_flag = False
        self.polls_since_free = 0
        self.queue_reads = 0
        self.uploads: dict[str, bytes] = {}
        self.files: dict[tuple[str, str], bytes] = {}  # (subfolder, filename) -> png
        self.prompts: dict[str, dict[str, Any]] = {}  # prompt_id -> state
        self.running_order: list[str] = []
        self.requests: list[Recorded] = []
        self.ws_clients: dict[str, FakeWs] = {}
        self.interrupted: list[str] = []
        self.vram_at_prompt: list[int] = []  # device VRAM (MB) at the moment each /prompt arrived
        self.deleted: list[str] = []

    # ------------------------------------------------------------------ helpers
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    async def ws_connect(self, url: str) -> FakeWs:
        match = re.search(r"clientId=([^&]+)", url)
        assert match, url
        ws = FakeWs(self, match.group(1))
        self.ws_clients[ws.client_id] = ws
        return ws

    def paths(self, method: str | None = None) -> list[str]:
        return [r.path for r in self.requests if method is None or r.method == method]

    def find(self, path: str) -> list[Recorded]:
        return [r for r in self.requests if r.path == path]

    def all_request_text(self) -> str:
        parts: list[str] = []
        for r in self.requests:
            parts.append(r.path + json.dumps(r.query))
            parts.append(json.dumps(r.json, sort_keys=True, default=str))
            parts.append(json.dumps(r.form))
            parts.append(r.upload_name or "")
        return "\n".join(parts)

    def _stats(self) -> dict[str, Any]:
        total = 16 * 1024**3
        mb = 1024 * 1024
        torch_total = (self.vram_mb + 300) * mb
        device: dict[str, Any] = {
            "name": "cuda:0 FakeGPU",
            "type": "cuda" if not self.no_gpu else "cpu",
            "vram_total": total,
            "vram_free": total - (self.vram_mb + 1500) * mb,
            "torch_vram_total": torch_total,
            "torch_vram_free": 300 * mb,
        }
        return {"system": {"comfyui_version": "0.45.2-fake"}, "devices": [device]}

    def _tick_free(self) -> None:
        if self.free_flag and not self.free_never_applies:
            self.polls_since_free += 1
            if self.polls_since_free >= self.free_delay_polls:
                self.vram_mb = 200
                self.free_flag = False
                self.polls_since_free = 0

    def _object_info(self, node: str) -> dict[str, Any]:
        if node in self.missing_nodes:
            return {}
        for f in self.manifest.files:
            if f.loader.node == node:
                options = [
                    g.filename
                    for g in self.manifest.files
                    if g.loader.node == node
                    and g.loader.input == f.loader.input
                    and g.filename not in self.missing_files
                ]
                return {node: {"input": {"required": {f.loader.input: [options]}}}}
        return {node: {"input": {"required": {}}}}

    # ------------------------------------------------------------------ handler
    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("fake comfy is down", request=request)
        path = request.url.path
        rec = Recorded(request.method, path, dict(request.url.params))
        if request.method == "POST" and path == "/upload/image":
            return self._upload(request, rec)
        if request.method == "POST":
            try:
                rec.json = json.loads(request.content or b"null")
            except ValueError:
                rec.json = None
        self.requests.append(rec)

        if path == "/system_stats":
            self._tick_free()
            return httpx.Response(200, json=self._stats())
        if path.startswith("/object_info/"):
            return httpx.Response(200, json=self._object_info(path.rsplit("/", 1)[-1]))
        if path == "/queue" and request.method == "GET":
            return self._queue()
        if path == "/queue" and request.method == "POST":
            ids = (rec.json or {}).get("delete", [])
            assert "clear" not in (rec.json or {}), "never clear the whole queue"
            self.deleted.extend(ids)
            self.running_order = [p for p in self.running_order if p not in ids]
            return httpx.Response(200, json={})
        if path == "/free":
            self.free_flag = True
            self.polls_since_free = 0
            return httpx.Response(200, json={})
        if path == "/interrupt":
            pid = (rec.json or {}).get("prompt_id", "")
            self.interrupted.append(pid)
            self.running_order = [p for p in self.running_order if p != pid]
            return httpx.Response(200, json={})
        if path == "/prompt":
            return self._submit(rec)
        if path.startswith("/history/"):
            return self._history(path.rsplit("/", 1)[-1])
        if path == "/view":
            key = (rec.query.get("subfolder", ""), rec.query["filename"])
            if key in self.files:
                return httpx.Response(200, content=self.files[key])
            return httpx.Response(404)
        return httpx.Response(404, json={"error": f"unknown route {path}"})

    def _upload(self, request: httpx.Request, rec: Recorded) -> httpx.Response:
        boundary = request.headers["content-type"].split("boundary=")[1].encode()
        name: str | None = None
        data = b""
        form: dict[str, str] = {}
        for part in request.content.split(b"--" + boundary):
            head, sep, rest = part.partition(b"\r\n\r\n")
            if not sep:
                continue
            body = rest[:-2] if rest.endswith(b"\r\n") else rest
            filename = re.search(rb'filename="([^"]+)"', head)
            field = re.search(rb'name="([^"]+)"', head)
            if filename:
                name, data = filename.group(1).decode(), body
            elif field:
                form[field.group(1).decode()] = body.decode()
        assert name is not None, "multipart upload without a file part"
        rec.upload_name = name
        rec.upload_bytes = data
        rec.form = form
        self.requests.append(rec)
        self.uploads[name] = data
        return httpx.Response(200, json={"name": name, "subfolder": "", "type": "input"})

    def _queue(self) -> httpx.Response:
        self.queue_reads += 1
        running = [[0, pid, {}, {"client_id": "x"}, []] for pid in self.running_order]
        pending: list[Any] = []
        if self.queue_reads <= self.foreign_polls:
            pending.append([1, "foreign-prompt-id", {}, {"client_id": "someone-else"}, []])
        return httpx.Response(200, json={"queue_running": running, "queue_pending": pending})

    def _submit(self, rec: Recorded) -> httpx.Response:
        body = rec.json
        wf = body["prompt"]
        by_title = {n["_meta"]["title"]: nid for nid, n in wf.items()}
        sampler = wf[by_title["Sampler"]]["inputs"]
        prompt_inputs = wf[by_title["Prompt"]]["inputs"]
        # the edit template's Prompt node carries `prompt`, the t2i one (CLIPTextEncode) `text`
        prompt_text = (
            prompt_inputs["prompt"] if "prompt" in prompt_inputs else prompt_inputs["text"]
        )
        source_node = by_title.get("Source image")  # the t2i workflow has no source image
        source_name = wf[source_node]["inputs"]["image"] if source_node is not None else None
        prefix = wf[by_title["Save"]]["inputs"]["filename_prefix"]
        if source_name is not None and source_name not in self.uploads:
            return httpx.Response(
                400,
                json={
                    "error": {"type": "prompt_outputs_failed_validation", "message": "x"},
                    "node_errors": {
                        by_title["Source image"]: {
                            "errors": [
                                {"type": "value_not_in_list", "message": "Value not in list"}
                            ]
                        }
                    },
                },
            )
        self.vram_at_prompt.append(self.vram_mb)
        prompt_id = str(uuid.uuid4())
        subfolder, _, stem = prefix.rpartition("/")
        out_name = f"{stem}_00001_.png"
        source_bytes = self.uploads[source_name] if source_name is not None else None
        png = self.output_bytes_override or render_mock_image(
            source_bytes, prompt_text, int(sampler["seed"])
        )
        state: dict[str, Any] = {
            "polls": 0,
            "client_id": body.get("client_id"),
            "save_node": by_title["Save"],
            "subfolder": subfolder,
            "filename": out_name,
            "png": png,
            "fail": self.fail_with,
            "hang": self.hang,
        }
        self.prompts[prompt_id] = state
        self.running_order.append(prompt_id)
        ws = self.ws_clients.get(body.get("client_id", ""))
        if ws is not None:
            for step in range(1, self.steps + 1):
                ws.queue.put_nowait(
                    json.dumps(
                        {
                            "type": "progress",
                            "data": {"value": step, "max": self.steps, "prompt_id": prompt_id},
                        }
                    )
                )
        return httpx.Response(200, json={"prompt_id": prompt_id, "number": 1, "node_errors": {}})

    def _history(self, prompt_id: str) -> httpx.Response:
        state = self.prompts.get(prompt_id)
        if state is None or state["hang"]:
            return httpx.Response(200, json={})
        state["polls"] += 1
        if prompt_id in self.interrupted:
            return httpx.Response(200, json={})
        if state["polls"] < self.run_polls:
            return httpx.Response(200, json={})
        if prompt_id in self.running_order:
            self.running_order.remove(prompt_id)
        if state["fail"]:
            text = (
                "Allocation on device 0 would exceed allowed memory. CUDA out of memory"
                if state["fail"] == "oom"
                else "Something exploded in KSampler"
            )
            return httpx.Response(
                200,
                json={
                    prompt_id: {
                        "outputs": {},
                        "status": {
                            "status_str": "error",
                            "completed": False,
                            "messages": [["execution_error", {"exception_message": text}]],
                        },
                    }
                },
            )
        self.vram_mb = LOADED_MB  # models stay warm after a job, like real ComfyUI
        self.files[(state["subfolder"], state["filename"])] = state["png"]
        images: list[dict[str, str]] = [
            {"filename": state["filename"], "subfolder": state["subfolder"], "type": "output"}
        ]
        if self.stale_output_first:
            stale = ("image-gen/old-job", "a1_00001_.png")
            self.files[stale] = b"STALE-FROM-ANOTHER-JOB"
            images.insert(0, {"filename": stale[1], "subfolder": stale[0], "type": "output"})
        return httpx.Response(
            200,
            json={
                prompt_id: {
                    "outputs": {state["save_node"]: {"images": images}},
                    "status": {"status_str": "success", "completed": True, "messages": []},
                }
            },
        )


class FakeTime:
    """Deterministic clock: `sleep` advances time instantly."""

    def __init__(self) -> None:
        self.now = 1000.0

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)


def template_path() -> Path:
    return Path(__file__).resolve().parents[2] / "workflows" / "image-edit.json"


Handler = Callable[[httpx.Request], httpx.Response]
