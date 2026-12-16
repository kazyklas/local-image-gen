# Troubleshooting

The start page and `GET /readyz` list failing checks **by name**. Look at the JSON first:

```bash
curl -s http://127.0.0.1:8765/readyz | jq '{ready, reasons, warnings}'
```

| Check name (in `reasons`) | Meaning | What to do |
|---|---|---|
| `comfyui_unreachable` | The app cannot talk to ComfyUI at `COMFY_URL`. | Bundled: `make logs`, is the `comfyui` container up and still booting (first start installs node dependencies, a few minutes)? External: is ComfyUI running, and does it listen on an address the container can reach? A ComfyUI bound to `127.0.0.1` on the host is not reachable from a bridged container, use `-f compose.host-network.yaml` (see README). |
| `gpu_not_visible` | ComfyUI is up but sees no CUDA device. | Check `nvidia-smi` on the host; Podman needs the NVIDIA Container Toolkit's CDI spec: `sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml`. `podman run --rm --device nvidia.com/gpu=all ubuntu nvidia-smi` must work before the stack can. |
| `node_missing:UnetLoaderGGUF` | The ComfyUI-GGUF custom node is not loaded. | Run `make models` (it clones the node at the pinned commit), then restart ComfyUI: `podman-compose restart comfyui`. If it is still missing, read the ComfyUI log for a failed `import` of the node (its Python dependencies are installed on the container's first start). |
| `node_missing:TextEncodeQwenImageEditPlus` | This node is part of core ComfyUI. | Your ComfyUI is too old. The bundled image pin is known to work (ComfyUI 0.45.2). |
| `model_missing:<file>` | A required model file is not visible to ComfyUI. | Run `make models`. With an external ComfyUI, the file must be in that ComfyUI's `models/` folder under the name in `models.json`; restart or refresh ComfyUI after copying. Optional files only produce a warning. |
| `data_not_writable` | The app cannot write to `/data`. | The host folder (`DATA_HOST_DIR`) must be writable for `PUID:PGID`: `sudo chown -R 1000:1000 data`, or set `PUID`/`PGID` in `.env` to your ids (`id -u`, `id -g`). |
| `low_disk` (warning) | Less than `MIN_FREE_DISK_GB` free. | Delete old jobs on the history page, or free space. |

## Jobs

| Message | Cause |
|---|---|
| `vram_not_released` | After `/free`, ComfyUI still holds more than `VRAM_RELEASED_MAX_MB` of VRAM for `FREE_VERIFY_TIMEOUT_S` seconds. Something else may be using ComfyUI (open ComfyUI UI?), or the card is too full. Close other GPU programs and retry; `FREE_VERIFY_MODE=warn` continues anyway but loses the clean-context guarantee. |
| `backend_busy` | Another client has jobs queued in the same ComfyUI. The app waits `QUEUE_WAIT_S` and then gives up. It never clears someone else's queue. |
| `out_of_memory` | The GPU ran out of memory. Lower the megapixel budget, close desktop apps using the GPU, or raise `COMFY_RESERVE_VRAM_GB` only if the desktop needs it. 16 GB is the tested minimum. |
| `attempt_timeout` | One image took longer than the preset's timeout (`presets.yaml`). The other variants still run. Retry just that one from the job page. |
| `backend_unavailable` | ComfyUI went away mid-job (crash, restart). Finished variants are kept. Start ComfyUI again and press Retry. |

## Other

* **Port in use:** set `APP_PORT` in `.env`.
* **First job is slow:** every job starts with the GPU freed, so the model is loaded from disk again
  (54-133 s depending on the preset, see the README). This is the price of the clean-context guarantee.
* **`make models` fails with HTTP 429 or 401:** Hugging Face rate-limits anonymous clients. Put a
  read-only token in your environment for that one command (`HF_TOKEN=... make models`); never write
  it into a file that is committed. Downloads resume where they stopped.
* **Everything is root-owned in `comfy-data/`:** run Podman rootless (as your user, not with `sudo`):
  rootless Podman maps the container's root onto your user.
* **Ollama keeps VRAM:** set `OLLAMA_URL=http://host.containers.internal:11434` so models are unloaded
  before each job.
* **Nothing helps:** `make logs` (JSON lines, each with a `request_id`), then open an issue with
  the output of `/readyz` and the relevant log lines. Do not paste tokens.
* **`.env` values seem to be ignored:** compose gives variables exported in your shell priority over
  `.env`. Check `env | grep -E 'COMFY|APP_|DATA_'`; on a host where something exports `COMFY_URL`
  (for example a ComfyUI helper CLI) the app container would look for ComfyUI at that address. Run
  with `env -u COMFY_URL make up` or unset it.
* **`make up` keeps an old app image:** `podman-compose up` does not recreate running
  containers. Run `make down up` after updating the source (`make up` itself rebuilds the image).
* **"groupadd: GID '100' already exists" / "Permission denied" on `/data`:** use the current
  Dockerfile and `compose.yaml`, which keeps your user id inside the app container
  (`userns_mode: keep-id`).
