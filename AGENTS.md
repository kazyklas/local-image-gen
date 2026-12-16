# AGENTS.md

Guidance for AI coding agents (and humans) working in this repository.
Source of truth; `CLAUDE.md` imports this file. **Update this file in the same
commit as any change to layout, commands, env vars or conventions.**
`scripts/check-agent-docs.sh` (CI, pre-commit, `make check`) enforces it.

## What this is
`image-gen`: self-hosted web app. Upload an image + prompt, get 1–5 edited
variants from a local GPU model, browse them in a gallery and a persistent
history. It also generates images from text alone (`mode=t2i`, Qwen-Image-2512
via `workflows/t2i.json` + the optional entries in `models.json`; aspect ratio
instead of megapixels). Runs in containers. Open source (MIT).

## Status
v0.1.0 is feature complete and release-ready. The presets carry measured baseline values from a
real GPU run (`docs/BACKENDS.md`); deviations and defaults are recorded in `docs/DECISIONS.md`.
Read the docs before changing anything.

## Layout
```
docs/                       DECISIONS.md, BACKENDS.md (backends + Phase 0 numbers), nixos.md,
                            TROUBLESHOOTING.md, ARCHITECTURE.md, screenshots/, examples/
src/image_gen/              application package
  config.py                 Settings (env vars, SecretStr for secrets)
  errors.py logging.py version.py presets.py models_manifest.py healthcheck.py bootstrap.py __main__.py
  api/                      app factory, middleware (request id, body limit), readiness, security (auth, CSRF,
                            headers), ratelimit, metrics, health + job routes
  backends/                 base.py (Protocol), comfyui.py, comfy_checks.py, workflow.py, ollama_unload.py, mock.py, restarter.py, factory.py
  storage/                  ids.py (UUIDv7), images.py (validation, working copy), store.py (files + meta.json)
  jobs/                     models.py (JobMeta schema), queue.py (JobManager), runner.py (clean-context sequence), events.py (SSE hub)
  web/                      Jinja2 templates + static assets (no build step; fonts are Geist +
                            Geist Mono, self-hosted woff2 under static/fonts/, OFL licences included),
                            strings.py (i18n)
tests/{unit,integration,canary,e2e,gpu}/ + tests/fakes/comfy_fake.py (fake ComfyUI)
                            pytest; markers `gpu` and `e2e` are excluded from `make test`
scripts/                    check-agent-docs.sh, check-no-secrets.sh, check-commits.sh, ensure-data-dirs.sh,
                            phase0_baseline.py build-site.sh
presets.yaml models.json workflows/image-edit.json workflows/t2i.json   data, not code
Dockerfile (built by Podman) compose.yaml compose.comfy-publish.yaml compose.isolation.yaml compose.host-network.yaml
Makefile .env.example pyproject.toml uv.lock
site/                       project website (static HTML/CSS, staticwebapp.config.json, 404.html);
                            `make site` adds the app's tokens, fonts and docs images into _site/
.github/                    CI + release + website (Azure Static Web Apps) workflows, Dependabot,
                            issue/PR templates
LICENSE README.md CHANGELOG.md CONTRIBUTING.md SECURITY.md CODE_OF_CONDUCT.md
```

## Commands
Run `make help` for the list. On systems without `make` (e.g. NixOS):
`nix shell nixpkgs#gnumake` (no host changes).
- `make dev` run locally with the mock backend (http://127.0.0.1:8765)
- `make lint` ruff check, ruff format --check, mypy --strict
- `make test` unit + integration tests, coverage gate (85 %), no GPU, no network
- `make fmt` format and auto-fix
- `make check` agent-docs, secrets, commit-message and compose-file checks
- `make ci` = lint + test + check (what CI runs, minus e2e, audit and the Podman image build job)
- `make site` / `make site-serve` assemble the website into `_site/` / serve it on http://127.0.0.1:8771
- `make test-e2e` Playwright browser tests with `BACKEND=mock` (`E2E_CHROME=/path` uses an installed browser); `make screenshots`
- `make test-gpu` real ComfyUI + GPU tests, manual only (never in CI)
- `make audit` pip-audit over the locked dependencies (needs network)
- `make up` / `make down` / `make logs` the compose stack (`up` and `models` first run `scripts/ensure-data-dirs.sh`: creates `DATA_HOST_DIR` and `COMFY_DATA_DIR` as your user before the container engine touches them)
- `make models` download the model pack + pin the ComfyUI-GGUF node (explicit, never silent)
- `make help` lists the targets

## Environment variables
Every variable is listed in `.env.example` (empty value = built-in default; secrets
are never given a default). Secrets: `AUTH_TOKEN`, `AUTH_TOKEN_FILE`, `HF_TOKEN`:
never read, print, log or commit them.

| Variable | Purpose |
|---|---|
| `COMPOSE_PROFILES` | `bundled` (ComfyUI container) or `external-comfyui` |
| `APP_PUBLISH_HOST`, `APP_HOST`, `APP_PORT` | bind address / port (default 127.0.0.1:8765) |
| `PUID`, `PGID` | run-as user of the app container |
| `DATA_HOST_DIR`, `DATA_DIR` | job storage volume (host dir / path in container) |
| `LOG_LEVEL`, `LOG_FORMAT` | logging (`json` or `text`) |
| `METRICS_ENABLED` | expose `/metrics` |
| `BACKEND` | `comfyui` or `mock` |
| `COMFY_URL`, `COMFY_DATA_DIR`, `COMFY_IMAGE`, `COMFY_RESERVE_VRAM_GB` | ComfyUI connection and container |
| `OLLAMA_URL` | unload Ollama models before jobs (empty = skip) |
| `ISOLATION`, `COMFY_CONTAINER_NAME`, `CONTAINER_SOCKET`, `CONTAINER_SOCKET_HOST` | `restart` mode |
| `ATTEMPT_TIMEOUT_S`, `QUEUE_WAIT_S` | per-attempt timeout, wait for foreign ComfyUI jobs |
| `FREE_VERIFY_TIMEOUT_S`, `VRAM_RELEASED_MAX_MB`, `FREE_VERIFY_MODE` | `/free` verification |
| `MAX_UPLOAD_MB`, `MAX_PIXELS`, `MAX_MEGAPIXELS`, `MAX_QUEUE`, `MIN_FREE_DISK_GB` | limits |
| `RATE_LIMIT_SUBMIT_PER_MIN`, `RETENTION_DAYS` | submit throttle, optional auto-delete |
| `AUTH_TOKEN`, `AUTH_TOKEN_FILE`, `TRUSTED_PROXIES` | optional shared token, proxy trust |
| `HF_TOKEN` | optional, only for `make models` |
| `PRESETS_PATH`, `WORKFLOW_PATH`, `T2I_WORKFLOW_PATH`, `MODELS_MANIFEST_PATH` | shipped data files (set by the Dockerfile) |

## Conventions
- Python 3.12, FastAPI, ruff, mypy --strict, pytest. No Node build step. uv + `uv.lock`.
- Backends implement one interface (`check`, `free`, `edit`, `generate`; plus `aclose`); the job
  runner is backend-agnostic. ComfyUI (Qwen-Image-Edit-2511 for edits, Qwen-Image-2512 for
  text-to-image) is the backend; Ollama is a possible later experimental adapter.
- **Clean context per run is a hard requirement**: `/free` ComfyUI before and after each job (request + verify),
  fresh workflow copy, explicit seed and unique filenames per attempt, no app-side caches.
  No module-level mutable state in `backends/` or `jobs/`. Covered by the canary test.
- Persistence is plain files under `/data/jobs/<id>/` with a `meta.json` sidecar.
- Conventional Commits (scopes: api backends jobs storage web container ci docs deps deps-dev tests presets security release).
  Never commit secrets, `.env`, models or user images.
- A failing test is a blocker: never `xfail`/skip to get green, never loosen `mypy --strict`.
  No `# type: ignore` without a comment; no swallowed exceptions.
- Tests never touch the network or a GPU (`--disable-socket`); external services are faked
  (`MockBackend`, `tests/fakes/comfy_fake.py`, `httpx.MockTransport`).
- UI strings only through the i18n dictionary; no inline script/style in HTML (strict CSP).

## Gotchas
- Podman only: `make` runs `podman-compose` (not `podman compose`, which hands off to
  docker-compose when that is installed) and exports `BUILDAH_FORMAT=docker` (image format; OCI drops
  HEALTHCHECK). Do not add Docker-only compose keys (`deploy:` GPU blocks, `host-gateway`).
- Ollama image editing is experimental and unconfirmed; it is not used as a backend.
- The ComfyUI workflow and bootstrap are adapted from a NixOS ComfyUI deployment
  (attribution: `workflows/README.md` and the module docstrings).
- The 16 GB test GPU may be shared with a desktop session and other ComfyUI instances;
  always release VRAM when done.
- ComfyUI `/free` is asynchronous (it only sets a flag); the backend verifies via `/system_stats`.
- ComfyUI has no auth: never publish it beyond localhost.
