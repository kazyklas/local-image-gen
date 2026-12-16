# Architecture

```mermaid
flowchart LR
  B[Browser] -->|HTTP, SSE| A[image-gen app<br/>FastAPI]
  A -->|HTTP + WebSocket| C[ComfyUI<br/>bundled or your own]
  C --> G[(GPU)]
  A -->|plain files| D[(/data/jobs/ID/<br/>meta.json, images)]
  A -.->|unload, optional| O[Ollama]
  A -.->|restart, optional| E[container engine]
```

## Modules (`src/image_gen/`)

| Package | Responsibility |
|---|---|
| `api/` | App factory and lifespan, middleware (request id, body-size limit, security headers), auth/CSRF, rate limit, metrics, readiness, JSON routes for jobs |
| `web/` | Jinja2 templates, vanilla ES modules and CSS (no build step), UI strings |
| `jobs/` | `JobManager` (serial queue, one worker), the runner (the clean-context sequence), event hub for SSE |
| `backends/` | `Backend` protocol (`check`, `free`, `edit`), ComfyUI and mock backends, workflow builder, Ollama unload, container restarter |
| `storage/` | Job ids (UUIDv7), upload validation and working-copy creation, file store with atomic `meta.json` |
| top level | `config.py` (settings), `presets.py`, `models_manifest.py`, `bootstrap.py` (`make models`), `errors.py`, `logging.py` |

## One job

1. `POST /jobs` validates the upload by content (magic bytes, size, pixel count), stores the
   **untouched** bytes as `source.<ext>`, writes `meta.json` (status `queued`) and enqueues the job.
2. The single worker takes the next job and runs the **clean-context sequence**:
   1. wait while another client has jobs in ComfyUI's queue (`QUEUE_WAIT_S`);
   2. ask Ollama to unload its models (only if `OLLAMA_URL` is set);
   3. `POST /free`, then poll `/system_stats` until torch VRAM is below `VRAM_RELEASED_MAX_MB`
      (`/free` only sets a flag in ComfyUI, so asking is not enough);
   4. for each attempt: build the working copy (EXIF applied, metadata stripped, resized) in
      memory, re-read the workflow template from disk, patch prompt/seed (`base seed + n`)/preset,
      upload the image under a unique name, submit with a new `client_id`, follow progress on the
      WebSocket, fetch only the files ComfyUI reports for that prompt id, store result and
      thumbnail, publish an event;
   5. `finally`: `/free` again (also after cancel or failure), optionally restart the ComfyUI
      container (`ISOLATION=restart`).
3. An attempt failure is recorded (error code, message) and the job continues; the final status is
   `done`, `partial`, `failed` or `cancelled`.
4. The browser follows `GET /jobs/<id>/events` (SSE). On reconnect it gets a fresh snapshot first.

## Persistence

```
/data/jobs/<uuidv7>/
  meta.json          schema_version 1: settings, seeds, per-attempt status and timings, model, versions
  source.<ext>       upload, byte for byte
  thumb-source.webp
  result-N.png  thumb-N.webp
```

`meta.json` is written to a temp file, fsynced and renamed, so a crash leaves the old file intact.
At start the store scans `/data/jobs`; a job that was `queued` or `running` becomes `interrupted`;
a folder with a corrupt `meta.json` is reported and skipped. Only job ids are kept in memory, never
prompts or images.

## Why these choices

Short records with reasons and sources are in [DECISIONS.md](DECISIONS.md).
Measurements behind the presets are in [BACKENDS.md](BACKENDS.md).
