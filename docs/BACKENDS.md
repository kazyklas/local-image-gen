# Backends

The job runner talks to one interface (`src/image_gen/backends/base.py`): `check()` (is it ready,
and if not, why), `free()` (release the GPU and verify that it happened) and
`edit(image, prompt, params, seed)` (one image per call). Everything else is in the backend.

| Backend | Status | Notes |
|---|---|---|
| `comfyui` | the real backend | ComfyUI + Qwen-Image-Edit-2511 (GGUF Q4_K_M) + Lightning LoRA, all talked to over HTTP/WebSocket only (no shared filesystem), so an external ComfyUI works. |
| `mock` | development and tests | Builds the real workflow graph but returns generated pictures; no GPU. The UI shows a "MOCK BACKEND" banner. |
| Ollama | not a backend | Ollama image *editing* is experimental and unconfirmed. The app only asks Ollama to unload its models (`OLLAMA_URL`) so they do not hold VRAM. |

## What a ComfyUI job does (clean context per run)

1. Unload Ollama models (if `OLLAMA_URL` is set), then `POST /free` and **verify** with
   `/system_stats` that torch VRAM dropped below `VRAM_RELEASED_MAX_MB` (the call itself is
   asynchronous). If it does not drop within `FREE_VERIFY_TIMEOUT_S`, the job fails with a clear
   message (`FREE_VERIFY_MODE=warn` continues with a warning instead).
2. For every attempt: re-read the workflow template from disk (a fresh copy), upload the image under
   a unique name, set an explicit seed (`base seed + attempt number`), queue it, follow progress.
3. `/free` again, and optionally restart the ComfyUI container (`ISOLATION=restart`, slow).

No prompt, image or result is cached in the app process. This is covered by the canary test
(`tests/canary/test_clean_context.py`, fake ComfyUI) and `tests/gpu/test_real_comfyui.py` (real
GPU).

## Minimum hardware (from the measurements below)

* NVIDIA GPU with **16 GB** VRAM. Peak use with the default models is 14.7 GB (device-wide, so a
  desktop session counts). Smaller cards are untested.
* **About 24 GB of RAM** free while a job loads the models (measured with 30 GB total; free RAM
  dipped to 3 GB during a cold load). Less RAM works only if the OS can keep the page cache small.
* **About 25 GB of disk** for the models (23.3 GB required, +0.85 GB optional) plus job history.

# Measured baseline (Phase 0, real GPU)

Run on 2026-11-15 with `scripts/phase0_baseline.py`
(ComfyUI 0.45.2, RTX 5070 Ti 16 GB shared with a desktop session, 30 GB RAM, Qwen-Image-Edit-2511
Q4_K_M + Lightning LoRA). Input: a synthetic scene drawn in code (no photo, nothing to license);
prompt "make it a snowy winter scene with falling snow"; output 1.0 MP unless stated.
Raw results: `phase0-results.json` was written to the run's scratch directory; the numbers below
are copied from it.

## Presets (1.0 MP)

| Preset | Steps / CFG / LoRA | Cold (model load after `/free`) | Warm (next image, same job) | Peak VRAM (device-wide) |
|---|---|---|---|---|
| fast | 4 / 1.0 / 8-step LoRA | 54.2 s | 14.0 s | 14.7 GB |
| balanced | 8 / 1.0 / 8-step LoRA | 73.3 s | 26.1 s | 14.8 GB |
| quality | 20 / 4.0 / none | 132.6 s | 107.2 s | 14.6 GB |
| (reference: 40 / 4.0) | 40 / 4.0 / none | 236.6 s | 213.4 s | 14.6 GB |

The 40-step run is Qwen's own reference setting; it took twice as long as 20 steps and was not
adopted. Because the app calls `/free` before every job, the first image of a job is "cold".
Cold time varies with free RAM (another run of the balanced settings took 38 s and 66 s while
the host was under memory pressure: page cache had to be refilled).

Visual check of the three outputs: all three are coherent snow edits of the input; `quality` is
the smoothest, `fast` and `balanced` are more cartoon-like on this synthetic input. This is one
image, not a benchmark of edit quality.

## Experiments

| | Question | Result | Consequence |
|---|---|---|---|
| E1 | Does `/free` release VRAM, and how fast? | Device VRAM went 10.2 GB to 2.2 GB in 1.5 s (right after a job) and in 1.8 s (after 40 s idle). Device idle baseline is 1.0 GB (desktop); after `/free` it settles at about 2.4 GB (CUDA context etc.). ComfyUI's own torch allocator reports about 32 MiB when idle. | `/free` is asynchronous but fast. The backend verifies the **torch** figure (limit `VRAM_RELEASED_MAX_MB=1536`), not the device-wide one. `FREE_VERIFY_TIMEOUT_S` default lowered from 60 to 30 s. |
| E2 | What do `/interrupt` and queue deletion do? | `/interrupt` stops the running prompt (history status `error`, message `execution_interrupted`) but only at a step boundary: 19.4 s in the test. Pending queue items are removed with `POST /queue {"delete": [id]}`; `/interrupt` does not touch them. | Cancel is "stops within one step", not instant. Documented in the README. |
| E3 | Does the negative prompt work at CFG 1.0? | At CFG 1.0 two runs with and without a negative prompt are pixel-identical (no differing pixels; the PNG bytes differ only in embedded metadata). At CFG 4.0 the outputs differ (compared by bytes only, not analysed further). | `negative_effective: false` for `fast` and `balanced`, `true` for `quality`; the UI says so. |
| E4 | Largest output size that fits 16 GB? | 1.0, 2.0, 3.0 and 4.0 MP all completed with the 8-step preset: 36 s, 47 s, 63 s and 80 s; peak device VRAM stayed below 14.8 GB. | `MAX_MEGAPIXELS` stays at the conservative default 2.0 (the UI limit); 4.0 is verified to work for `balanced`. `quality` at 4 MP was not measured and would exceed its timeout. |

## What was not measured

* The optional 4-step LoRA (not downloaded; the `fast` preset uses the 8-step LoRA at 4 steps).
* Several consecutive jobs for thermal or memory drift; two real jobs are covered by
  `tests/gpu/test_real_comfyui.py`.
* Other GPUs, other ComfyUI versions, CUDA OOM behaviour on smaller cards.
* Text-to-image with `scripts/phase0_baseline.py`: the script only drives the edit workflow.
  The text-to-image numbers below come from jobs submitted through the app instead.

## Text-to-image (Qwen-Image-2512)

Measured 2026-12-16 through the running app (`POST /jobs` with `mode=t2i`), RTX 5070 Ti 16 GB,
ComfyUI 0.46.0, Qwen-Image-2512 Q4_K_M, default 1:1 format (1328 x 1328, about 1.8 MP), one job
per preset with 2 variants, seeds 42 and 43. "First" includes loading the model after the app's
`/free`; "second" is the next variant of the same job. Peak VRAM is device-wide (includes about
1 GB of desktop).

| Preset | Settings | First image | Second image | Peak VRAM |
|---|---|---|---|---|
| `fast` | 4 steps, CFG 1.0, 2512-Lightning 8-step LoRA | 40 s | 13 s | 14.6 GB |
| `balanced` | 8 steps, CFG 1.0, 2512-Lightning 8-step LoRA | 41 s | 24 s | 14.6 GB |
| `quality` | 50 steps, CFG 4.0, no LoRA | 242 s | 223 s | 14.6 GB |

* `fast` was measured again on its own: a first run overlapped with another queued job and gave
  33 s / 39 s, which is not a clean number.
* Quality by eye (prompt: "a cozy wooden cabin in a snowy pine forest at dusk, warm light in the
  windows"): `fast` is coherent but shows a cross-hatch texture in foliage and snow (the 8-step
  LoRA run at 4 steps); `balanced` is clean; `quality` looks the most photographic. `balanced`
  is the sensible default for text-to-image as well.
* These numbers are the `t2i:` `measured` blocks in `presets.yaml`; the start page shows them in
  text-to-image mode.
