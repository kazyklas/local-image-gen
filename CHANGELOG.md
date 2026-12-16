# Changelog

All notable changes are documented here. The format follows
[Keep a Changelog 1.1](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Project website (`site/`, deployed to Azure Static Web Apps by `.github/workflows/site.yml`).

### Changed
- Redesigned the app UI: dark-first "premium" direction with a lit teal backdrop, glass panels,
  hairline geometry and Geist + Geist Mono (self-hosted, OFL) replacing the editorial direction's
  Instrument Serif + Inter (those font files are gone); the start page, job page, history,
  lightbox and mobile layout were all rebuilt on this system, and the website now uses the same
  tokens and patterns so both read as one product. CSS, templates and a live summary line on the
  start page; the API is
  unchanged, and there is still no build step.

### Fixed
- The job page no longer shows a "Connection lost" notice when the server ends the SSE stream
  right after a finished job; it only claims a lost connection while the job is still running.

## [0.1.0] - 2026-12-16

### Added
- Text-to-image: a "Generate from text" mode on the start page (Qwen-Image-2512 GGUF Q4_K_M,
  optional 2512-Lightning LoRA, `workflows/t2i.json`). Aspect-ratio picker instead of
  megapixels; jobs from text have no original (history cover falls back to the first result,
  lightbox hides the compare). The two model files are optional in `models.json` and the
  presets' `t2i:` sections were measured through the app (docs/BACKENDS.md).
- Prompt-based image editing with Qwen-Image-Edit-2511 (GGUF Q4_K_M) through ComfyUI, with `fast`,
  `balanced` and `quality` presets measured on an RTX 5070 Ti.
- 1 to 5 variants per job with explicit seeds (`base + n`), shown as they finish (SSE), cancel,
  retry of failed variants, serial queue with positions.
- Clean context per run: GPU freed and verified before and after each job, fresh workflow and
  unique file names per attempt, no app-side caches; canary test and real-GPU test.
- Persistent history as plain files with an atomic `meta.json`, thumbnails, "reuse settings",
  "use as new source", disk usage and manual clean-up.
- Responsive light/dark UI with keyboard-accessible lightbox (swipe, compare, download).
- Security: optional `AUTH_TOKEN`, CSRF protection, strict CSP, upload validation, submit rate limit.
- Structured JSON logs with request ids, optional Prometheus `/metrics`.
- Podman packaging (rootless, `podman-compose`, GPU through CDI), `make models` bootstrap with resumable, checksum-verified downloads,
  startup checks reported on the start page and at `/readyz`.
- Mock backend for development without a GPU.
- Documentation: README, architecture, backends and measurements, troubleshooting, NixOS guide,
  security policy, contributing guide.

### Changed
- Redesigned UI with an editorial direction: Instrument Serif display type with a self-hosted
  Inter (OFL, latin subsets, no CDN), a warm-paper light and noir-dark palette, pill actions,
  tracked uppercase labels and an always-noir lightbox. Pure CSS: templates, behaviour and the
  API are unchanged, and there is still no build step.
- Podman is the only supported container engine: `compose.yaml` passes the GPU through CDI and
  keeps your user id (`userns_mode: keep-id`), so `compose.podman.yaml` is gone; `make` runs
  `podman-compose`; CI and the release build the image with Podman.
- The start page shows measured text-to-image times per preset.

### Fixed
- Cancelling a job while ComfyUI is busy with someone else's work now takes effect at once (it used to wait for `QUEUE_WAIT_S`, then fail with `backend_busy`); the job page shows a "waiting" note with a countdown.
- `make models` and `make up` create the bind-mounted data folders as your user first, so the downloads and the app can write to them.
- The missing optional 4-step LoRA no longer causes a permanent warning banner (still listed in `/readyz`).
- The submit rate limit is applied before the upload is parsed; `HEAD` works on the pages and health endpoints.
- The lightbox screenshot in the docs showed an empty stage.
- Native form POSTs (sign in, sign out, clear history, use as source) no longer fail with 403 `forbidden_origin`: responses send `Referrer-Policy: same-origin` instead of `no-referrer`.
- Text-to-image is disabled in the UI and refused at submission (409 `model_missing`) while its optional model files are missing, instead of failing inside ComfyUI.

### Known issues
- The optional 4-step LoRA was not measured; `fast` uses the 8-step LoRA for 4 steps.
