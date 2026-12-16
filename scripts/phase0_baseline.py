"""Phase 0: measure the real ComfyUI workflow on the real GPU.

Run by hand, never in CI (needs the GPU and a running ComfyUI with the model pack):

    uv run python scripts/phase0_baseline.py --out /tmp/phase0

It drives the same code path the app uses (`ComfyUIBackend`) and additionally runs the
experiments that decide design questions:

* E1 `/free` semantics: how long until VRAM really drops, right after a job and after idling
* E2 `/interrupt {prompt_id}` on a running and on a pending prompt, `/queue {delete}`
* E3 does the negative prompt change the output at CFG 1.0?
* E4 megapixel limits (peak VRAM, OOM text)
* E5 system RAM needed and the `/system_stats` field names

Results are written to `<out>/phase0-results.json`; images stay in `<out>` (never committed).
The test image is synthetic (drawn here), so no personal photo is involved.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageChops, ImageDraw

from image_gen.backends.base import CancelToken, EditParams
from image_gen.backends.comfyui import ComfyUIBackend
from image_gen.backends.ollama_unload import unload_ollama
from image_gen.backends.workflow import build_workflow, find_node
from image_gen.config import Settings
from image_gen.errors import ImageGenError
from image_gen.models_manifest import load_manifest
from image_gen.presets import LoraSpec, PresetSpec

ROOT = Path(__file__).resolve().parents[1]
LORA8 = LoraSpec(name="Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors")
PROMPT = "make it a snowy winter scene with falling snow"
NEGATIVE = "a giant purple elephant, neon pink sky, text watermark"


def make_test_image(path: Path) -> bytes:
    """A drawn landscape: sky gradient, hills, a house, a sun. Synthetic, license-free."""
    w, h = 1024, 768
    img = Image.new("RGB", (w, h))
    px = img.load()
    assert px is not None
    for y in range(h):
        for x in range(w):
            px[x, y] = (110 + y // 12, 170 + y // 20, 235 - y // 12)
    d = ImageDraw.Draw(img)
    d.ellipse((780, 70, 900, 190), fill=(255, 225, 90))
    d.ellipse((-200, 520, 700, 1100), fill=(70, 150, 70))
    d.ellipse((400, 560, 1300, 1200), fill=(60, 135, 60))
    d.rectangle((330, 400, 560, 590), fill=(200, 80, 60))
    d.polygon([(300, 400), (445, 300), (590, 400)], fill=(90, 50, 40))
    d.rectangle((420, 480, 470, 590), fill=(70, 40, 20))
    d.rectangle((350, 440, 400, 490), fill=(240, 240, 200))
    out = io.BytesIO()
    img.save(out, format="PNG")
    path.write_bytes(out.getvalue())
    return out.getvalue()


def mem_available_mb() -> float:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return float(line.split()[1]) / 1024
    return -1.0


async def smi_used_mb() -> float:
    proc = await asyncio.create_subprocess_exec(
        "nvidia-smi",
        "--query-gpu=memory.used",
        "--format=csv,noheader,nounits",
        stdout=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    return float(out.decode().strip().splitlines()[0])


class Sampler:
    """Samples /system_stats + nvidia-smi + /proc/meminfo every `interval` seconds."""

    def __init__(self, client: httpx.AsyncClient, base: str, interval: float = 0.5) -> None:
        self.client, self.base, self.interval = client, base, interval
        self.rows: list[dict[str, float]] = []
        self._task: asyncio.Task[None] | None = None

    async def _run(self) -> None:
        t0 = time.monotonic()
        while True:
            row: dict[str, float] = {"t": time.monotonic() - t0}
            try:
                stats = (await self.client.get(f"{self.base}/system_stats", timeout=5)).json()
                dev = stats["devices"][0]
                row["dev_used_mb"] = (dev["vram_total"] - dev["vram_free"]) / 1048576
                row["torch_total_mb"] = dev.get("torch_vram_total", 0) / 1048576
                row["torch_free_mb"] = dev.get("torch_vram_free", 0) / 1048576
                row["smi_used_mb"] = await smi_used_mb()
                row["ram_avail_mb"] = mem_available_mb()
            except Exception as exc:
                row["error"] = float("nan")
                print("sampler error:", exc)
            self.rows.append(row)
            await asyncio.sleep(self.interval)

    def start(self) -> None:
        self.rows = []
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> dict[str, float]:
        assert self._task is not None
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)

        def col(name: str) -> list[float]:
            return [r[name] for r in self.rows if name in r]

        return {
            "samples": float(len(self.rows)),
            "peak_dev_used_mb": max(col("dev_used_mb"), default=-1),
            "peak_smi_used_mb": max(col("smi_used_mb"), default=-1),
            "peak_torch_total_mb": max(col("torch_total_mb"), default=-1),
            "min_ram_avail_mb": min(col("ram_avail_mb"), default=-1),
            "start_ram_avail_mb": col("ram_avail_mb")[0] if col("ram_avail_mb") else -1,
        }


def preset(steps: int, cfg: float, lora: LoraSpec | None, timeout_s: int = 1800) -> PresetSpec:
    return PresetSpec(label="p0", steps=steps, cfg=cfg, lora=lora, timeout_s=timeout_s)


async def device_used_mb(client: httpx.AsyncClient, base: str) -> float:
    dev = (await client.get(f"{base}/system_stats")).json()["devices"][0]
    return float((dev["vram_total"] - dev["vram_free"]) / 1048576)


async def free_and_time(
    client: httpx.AsyncClient, base: str, limit_s: float = 120, floor_mb: float = 2500
) -> dict[str, Any]:
    """POST /free then watch device VRAM; report when it falls below floor_mb."""
    before = await device_used_mb(client, base)
    t0 = time.monotonic()
    r = await client.post(f"{base}/free", json={"unload_models": True, "free_memory": True})
    trace: list[tuple[float, float]] = []
    released_at: float | None = None
    while time.monotonic() - t0 < limit_s:
        used = await device_used_mb(client, base)
        trace.append((round(time.monotonic() - t0, 2), round(used)))
        if used <= floor_mb and released_at is None:
            released_at = time.monotonic() - t0
            break
        await asyncio.sleep(0.25)
    return {
        "status": r.status_code,
        "used_before_mb": round(before),
        "released_after_s": released_at,
        "final_used_mb": trace[-1][1] if trace else None,
        "trace_head": trace[:6],
        "trace_tail": trace[-3:],
    }


def edit_params(
    job: str, attempt: int, p: PresetSpec, mp: float, negative: str | None
) -> EditParams:
    return EditParams(
        job_id=job,
        attempt=attempt,
        preset_name="p0",
        preset=p,
        negative=negative,
        megapixels=mp,
        filename_prefix=f"image-gen/{job}/a{attempt}",
        cancel=CancelToken(),
        on_progress=lambda e: None,
    )


async def timed_edit(
    backend: ComfyUIBackend,
    sampler: Sampler,
    src: bytes,
    p: PresetSpec,
    *,
    job: str,
    seed: int,
    mp: float = 1.0,
    negative: str | None = None,
    out_dir: Path,
    label: str,
) -> dict[str, Any]:
    sampler.start()
    t0 = time.monotonic()
    result: dict[str, Any] = {"label": label, "steps": p.steps, "cfg": p.cfg, "megapixels": mp}
    try:
        png = await backend.edit(src, PROMPT, edit_params(job, 1, p, mp, negative), seed)
        result["seconds"] = round(time.monotonic() - t0, 2)
        (out_dir / f"{label}.png").write_bytes(png)
        result["sha256"] = hashlib.sha256(png).hexdigest()
        with Image.open(io.BytesIO(png)) as im:
            result["output_size"] = list(im.size)
    except ImageGenError as exc:
        result["seconds"] = round(time.monotonic() - t0, 2)
        result["error"] = f"{exc.code}: {exc.detail or exc.user_message}"[:600]
    result.update(await sampler.stop())
    print(json.dumps({k: v for k, v in result.items() if k != "sha256"}))
    return result


async def experiment_interrupt(
    client: httpx.AsyncClient, base: str, settings: Settings, src: bytes
) -> dict[str, Any]:
    """E2: interrupt a *pending* prompt by id (must not kill the running one), then the running one."""
    out: dict[str, Any] = {}
    await client.post(
        f"{base}/upload/image",
        files={"image": ("p0-e2-source.png", src, "image/png")},
        data={"type": "input", "overwrite": "true"},
    )

    def wf(seed: int, steps: int) -> dict[str, Any]:
        return build_workflow(
            source_filename="p0-e2-source.png",
            prompt=PROMPT,
            negative=None,
            seed=seed,
            steps=steps,
            cfg=4.0,
            lora=None,
            shift=3.1,
            megapixels=1.0,
            filename_prefix=f"image-gen/p0-e2/s{seed}",
            template=settings.workflow_path,
        )

    async def submit(seed: int, steps: int) -> str:
        r = await client.post(
            f"{base}/prompt",
            json={"prompt": wf(seed, steps), "client_id": f"image-gen-p0-{seed}"},
        )
        return str(r.json()["prompt_id"])

    running = await submit(9001, 30)
    pending = await submit(9002, 30)
    await asyncio.sleep(6)
    q = (await client.get(f"{base}/queue")).json()
    out["queue_before"] = {
        "running": [i[1] for i in q["queue_running"]] == [running],
        "pending": [i[1] for i in q["queue_pending"]] == [pending],
    }
    r1 = await client.post(f"{base}/interrupt", json={"prompt_id": pending})
    await asyncio.sleep(3)
    q = (await client.get(f"{base}/queue")).json()
    out["interrupt_pending_status"] = r1.status_code
    out["after_interrupt_pending"] = {
        "running_still_ours": [i[1] for i in q["queue_running"]] == [running],
        "pending_still_there": [i[1] for i in q["queue_pending"]] == [pending],
    }
    r2 = await client.post(f"{base}/queue", json={"delete": [pending]})
    await asyncio.sleep(1)
    q = (await client.get(f"{base}/queue")).json()
    out["delete_pending_status"] = r2.status_code
    out["after_delete_pending"] = {
        "running_still_ours": [i[1] for i in q["queue_running"]] == [running],
        "pending_empty": q["queue_pending"] == [],
    }
    t0 = time.monotonic()
    r3 = await client.post(f"{base}/interrupt", json={"prompt_id": running})
    stopped = None
    while time.monotonic() - t0 < 60:
        q = (await client.get(f"{base}/queue")).json()
        if not q["queue_running"]:
            stopped = time.monotonic() - t0
            break
        await asyncio.sleep(0.25)
    hist = (await client.get(f"{base}/history/{running}")).json().get(running, {})
    out["interrupt_running"] = {
        "status": r3.status_code,
        "stopped_after_s": stopped,
        "history_status": hist.get("status", {}).get("status_str"),
        "history_messages": [m[0] for m in hist.get("status", {}).get("messages", [])],
    }
    return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--comfy-url", default="http://127.0.0.1:8188")
    ap.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--max-mp", type=float, default=4.0)
    ap.add_argument("--skip", default="", help="comma list of: presets,e1,e2,e3,e4")
    args = ap.parse_args()
    skip = set(args.skip.split(","))
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    src = make_test_image(out_dir / "test-input.png")
    settings = Settings(
        _env_file=None,
        comfy_url=args.comfy_url,
        workflow_path=ROOT / "workflows" / "image-edit.json",
        free_verify_timeout_s=120,
        vram_released_max_mb=2500,
        queue_wait_s=5,
    )
    manifest = load_manifest(ROOT / "models.json")
    results: dict[str, Any] = {"date": time.strftime("%Y-%m-%d"), "prompt": PROMPT}
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0)) as client:
        base = args.comfy_url
        # --- pre-flight: be polite on the shared GPU ---------------------------------
        queue = (await client.get(f"{base}/queue")).json()
        if queue["queue_running"] or queue["queue_pending"]:
            raise SystemExit("ComfyUI queue is not empty: refusing to share the GPU")
        print("ollama unloaded:", await unload_ollama(client, args.ollama_url))
        stats = (await client.get(f"{base}/system_stats")).json()
        results["comfyui_version"] = stats["system"]["comfyui_version"]
        results["system_stats_device_keys"] = sorted(stats["devices"][0])
        results["system_stats_idle"] = stats["devices"][0]
        results["smi_idle_mb"] = await smi_used_mb()
        results["ram_total_free_mb"] = mem_available_mb()
        check = await ComfyUIBackend(settings, client, manifest).check()
        results["check"] = [(i.name, i.ok) for i in check.items]
        backend = ComfyUIBackend(settings, client, manifest)
        sampler = Sampler(client, base)

        if "presets" not in skip:
            runs: list[dict[str, Any]] = []
            variants = [
                ("balanced-8step", preset(8, 1.0, LORA8), 1.0),
                ("fast-b-4step-lora8", preset(4, 1.0, LORA8), 1.0),
                ("quality-20step-cfg4", preset(20, 4.0, None), 1.0),
                ("quality-40step-cfg4", preset(40, 4.0, None), 1.0),
            ]
            for name, p, mp in variants:
                await free_and_time(client, base)  # cold: models unloaded first
                cold = await timed_edit(
                    backend,
                    sampler,
                    src,
                    p,
                    job=f"p0-{name}",
                    seed=1000,
                    mp=mp,
                    out_dir=out_dir,
                    label=f"{name}-cold",
                )
                warm = await timed_edit(
                    backend,
                    sampler,
                    src,
                    p,
                    job=f"p0-{name}",
                    seed=1001,
                    mp=mp,
                    out_dir=out_dir,
                    label=f"{name}-warm",
                )
                runs += [cold, warm]
            results["presets"] = runs

        if "e1" not in skip:
            e1: dict[str, Any] = {}
            p = preset(8, 1.0, LORA8)
            await timed_edit(
                backend, sampler, src, p, job="p0-e1a", seed=5, out_dir=out_dir, label="e1-load"
            )
            e1["free_right_after_job"] = await free_and_time(client, base)
            await timed_edit(
                backend, sampler, src, p, job="p0-e1b", seed=6, out_dir=out_dir, label="e1-load2"
            )
            await asyncio.sleep(40)  # worker is now blocked in its long idle wait
            e1["free_after_40s_idle"] = await free_and_time(client, base, limit_s=180)
            e1["idle_after_free_used_mb"] = round(await device_used_mb(client, base))
            results["e1_free"] = e1

        if "e2" not in skip:
            results["e2_interrupt"] = await experiment_interrupt(client, base, settings, src)
            await free_and_time(client, base)

        if "e3" not in skip:
            p = preset(8, 1.0, LORA8)
            a = await timed_edit(
                backend, sampler, src, p, job="p0-e3a", seed=77, out_dir=out_dir, label="e3-nonneg"
            )
            b = await timed_edit(
                backend,
                sampler,
                src,
                p,
                job="p0-e3b",
                seed=77,
                negative=NEGATIVE,
                out_dir=out_dir,
                label="e3-neg",
            )
            diff = ImageChops.difference(
                Image.open(out_dir / "e3-nonneg.png").convert("RGB"),
                Image.open(out_dir / "e3-neg.png").convert("RGB"),
            )
            results["e3_negative_cfg1"] = {
                "identical_bytes": a.get("sha256") == b.get("sha256"),
                "diff_bbox": diff.getbbox(),
            }
            q = preset(8, 4.0, LORA8)
            c = await timed_edit(
                backend,
                sampler,
                src,
                q,
                job="p0-e3c",
                seed=77,
                out_dir=out_dir,
                label="e3-cfg4-nonneg",
            )
            d = await timed_edit(
                backend,
                sampler,
                src,
                q,
                job="p0-e3d",
                seed=77,
                negative=NEGATIVE,
                out_dir=out_dir,
                label="e3-cfg4-neg",
            )
            results["e3_negative_cfg4"] = {"identical_bytes": c.get("sha256") == d.get("sha256")}

        if "e4" not in skip:
            e4: list[dict[str, Any]] = []
            p = preset(8, 1.0, LORA8)
            mp = 1.0
            while mp <= args.max_mp + 1e-6:
                r = await timed_edit(
                    backend,
                    sampler,
                    src,
                    p,
                    job=f"p0-e4-{mp}",
                    seed=3,
                    mp=mp,
                    out_dir=out_dir,
                    label=f"e4-{mp}mp",
                )
                e4.append(r)
                if "error" in r:
                    break
                mp += 1.0
            results["e4_megapixels"] = e4

        await free_and_time(client, base)
        results["final_used_mb"] = round(await device_used_mb(client, base))
        results["workflow_nodes_ok"] = find_node(
            json.loads((ROOT / "workflows" / "image-edit.json").read_text()), "Save"
        )
    (out_dir / "phase0-results.json").write_text(json.dumps(results, indent=2, default=str))
    print("wrote", out_dir / "phase0-results.json")


if __name__ == "__main__":
    asyncio.run(main())
