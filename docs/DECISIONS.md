# Decisions

Decisions made while designing and building image-gen, with reasons. This file is
the authoritative short record. New entries are appended at the bottom.

Status: **Locked** = decided and confirmed by the project maintainer. **Rec** = taken as the
documented default.

| ID | Decision | Status |
|---|---|---|
| D-01 | ComfyUI is the backend; Ollama is not an image backend in v0.1 (only the unload helper). | Locked |
| D-02 | Model: Qwen-Image-Edit-2511 GGUF Q4_K_M + Lightning LoRA via ComfyUI-GGUF pinned at `6ea2651e7df66d7585f6ffee804b20e92fb38b8a`. | Locked |
| D-04 | Stack: Python 3.12, FastAPI, uvicorn, httpx, Pillow, pydantic v2, uv, ruff, mypy --strict, pytest. | Locked |
| D-05 | Plain files + `meta.json`, atomic write, index rebuilt at start, half-written -> `interrupted`. | Locked |
| D-06 | Serial in-memory queue, one worker. | Locked |
| D-07 | Seeds are `base_seed + i`, always explicit and stored. | Locked |
| D-08 | Presets are data (`presets.yaml`); numbers come from measurement, unmeasured ones are `verified: false`. | Locked |
| D-09 | Frontend: Jinja2 + vanilla ES modules, no htmx (both were viable). Strict CSP stays simple. | Rec |
| D-10 | SSE via FastAPI native `EventSourceResponse` (FastAPI >= 0.135). | Rec |
| D-11 | `free()` = request + verify: `POST /free`, then poll `/system_stats` until VRAM is below a threshold; timeout -> `VramNotReleased`. | Rec |
| D-12 | Job ids: local UUIDv7 helper (`uuid.uuid7` needs Python 3.14). | Rec |
| D-13 | File exchange with ComfyUI is HTTP only (`/upload/image`, `/view`, `/history`); no shared volumes. | Rec |
| D-14 | Progress via ComfyUI WebSocket, `/history` polling as completion fallback. | Rec |
| D-15 | Backend Protocol methods: `check`, `free`, `edit`, plus `aclose`; cancel token and progress callback travel in `EditParams`. | Rec |
| D-16 | Cancel = `/interrupt {prompt_id}` + `/queue {delete:[id]}`, never `{clear:true}`. Foreign queue items -> wait `QUEUE_WAIT_S`, then `backend_busy`. | Rec |
| D-17 | `source.<ext>` keeps the validated upload bytes untouched; the backend gets an in-memory EXIF-transposed, metadata-stripped, downscaled working copy. | Rec |
| D-18 | Optional 4-step Lightning LoRA as an `optional` model-pack entry. | Rec |
| D-19 | `make lint` = ruff check + ruff format --check + mypy --strict; `make test` excludes `gpu`/`e2e`; extra targets documented in AGENTS.md. | Rec |
| D-20 | Locked deps with `uv.lock`; Python provided by uv. | Rec |
| D-21 | Base images pinned by digest. | Locked + Rec |
| D-22 | HEALTHCHECK without curl (`python -m image_gen.healthcheck`). | Rec |
| D-23 | Auth: `AUTH_TOKEN`/`AUTH_TOKEN_FILE`; Bearer header or HMAC cookie; constant-time compare. | Rec |
| D-24 | CSRF: SameSite=Strict cookie + Origin check + per-session token. | Rec |
| D-25 | Strict CSP without inline script/style. | Rec |
| D-26 | In-process token-bucket rate limit on submit. | Rec |
| D-27 | Lightbox is a native `<dialog>`. | Rec |
| D-28 | stdlib JSON logging, request ids; INFO never logs prompt text. | Rec |
| D-29 | Optional `prometheus-client` metrics with closed label sets. | Rec |
| D-30 | `ISOLATION=restart` via container-engine unix socket, opt-in `compose.isolation.yaml`. | Rec |
| D-31 | Compose: Docker GPU block + `compose.podman.yaml` CDI override; `external-comfyui` profile. Superseded by Q-17 (Podman only). | Rec |
| D-32 | `make models` runs a one-shot bootstrap service (`python -m image_gen.bootstrap`). | Rec |
| D-33 | Readiness checks over HTTP only. | Rec |
| D-34 | Default port 8765, bind 127.0.0.1. | Rec |
| D-35 | Conventional Commits. | Locked |
| D-36 | UI tests with Playwright (marker `e2e`). | Rec |
| D-37 | Coverage gate 85 % on `src/image_gen`. | Rec |
| D-38 | Mock backend modes (success, fail, OOM, busy, hang, slow). | Rec |
| D-39 | Licences go into the README only after the model card was opened; otherwise "unverified". | Locked |

## Implementation-time decisions and deviations

Appended while building. Each entry: what, why.

### Q-1 Local-only delivery
Delivery is local only: no push, no PR, no tag. The GitHub Actions files are written but
were not run; CI is proven with the same commands locally (`make ci`). Reports must not
claim "CI green".

### Q-2 Commit author
Commits use the repo owner's noreply identity (same as the initial commit),
not the host's global git identity, to keep an employer address out of an open
source repo.


### Q-3 Answers to the open questions (2026-11-15)
- BQ1: GPU work on this host is allowed, no time window. Free VRAM first (unload Ollama,
  `/free` ComfyUI). No photo supplied: Phase 0 uses a self-made or freely licensed test
  image that is never committed.
- BQ2: `nix shell` for make and a compose provider is allowed.
- BQ3: no `v0.1.0` tag. The finished, tested work is committed to local `main`; pushing is
  still not authorised.
- BQ4: LICENSE holder and SECURITY.md contact: Tomas Klas (no e-mail was given, so
  SECURITY.md points to GitHub private vulnerability reporting for the repository).

### Q-4 Job index holds ids only
The original requirements ask for an in-memory index rebuilt from disk, and also forbid in-process
caches of prompts or results. `JobStore` keeps only the sorted list of job ids in memory; every
`get`/`list` reads `meta.json` from disk.

### Q-5 `fast` preset ships as 8-step LoRA at 4 steps (candidate b)
It works with the required model pack only; candidate (a), the 4-step LoRA, is an optional
pack entry. Unverified until Phase 0.

### Q-6 CSRF Origin check compares host only (M7)
D-24 asks for an `Origin`/`Host` check. The implementation compares the host[:port] of `Origin`
with `Host` (or `X-Forwarded-Host` from a trusted proxy) and ignores the scheme. Reason: behind a
TLS-terminating proxy that is not listed in `TRUSTED_PROXIES` the app sees `http` while browsers
send `https://...`, and a scheme comparison would reject every legitimate POST. The cross-site
attack the check exists for is a different *host*; the per-session token is required on top.

### Q-7 `GET /csrf` (M7)
Original requirement: "state-changing request without CSRF token -> 403", also for scripts. Scripts have no page to
read the token from, so `GET /csrf` returns it (and sets the session cookie): `curl -c jar /csrf`,
then send the jar and `X-CSRF-Token`. A cross-origin page cannot read the response (same-origin
policy; `SameSite=Strict` cookie). Bearer-authenticated requests are exempt from the token (no
ambient credentials), but not from the Origin check.

### Q-8 Metrics route label (M7)
D-29 says `route` = route template. FastAPI 0.163 includes routers lazily (`_IncludedRouter`), so the
template is read from `scope["route"]` after routing instead of walking `app.routes`. It is
code-defined, never derived from the request path; no match -> `unmatched`.

### Q-9 Login throttle (M7, small addition)
Beyond the original scope: `POST /login` is limited to 10 attempts per minute per client IP (same token
bucket as the submit limiter) because the shared token is the only credential.

### Q-10 Explicit Tab trap in the lightbox (M6)
D-27 relies on the native `<dialog>` for the focus trap. In Chromium the Tab key still leaves a modal
dialog towards the browser UI (the e2e test caught it). `lightbox.js` therefore wraps Tab and
Shift+Tab between the first and last focusable control itself.

### Q-11 Rootless Podman support (M5)
Verified with `podman-compose` 1.6.0; three changes to the compose files:
`compose.podman.yaml` sets `userns_mode: keep-id` for `app` and `models` (otherwise uid 1000 in the
container is a sub-uid on the host and cannot write the bind mounts) and drops the `--uidmap` lines for
`comfyui` (rootless Podman already maps container root onto the user; the uidmaps are for rootful
systemd units and live in `docs/nixos.md`). The Dockerfile reuses an existing group id (gid 100
`users`, the NixOS default, exists in the Debian base image) and uses `useradd --non-unique`. Podman
builds OCI format by default, which drops `HEALTHCHECK`; the README tells Podman users to
`export BUILDAH_FORMAT=docker`.

### Q-12 `make up` rebuilds (M5)
`docker compose up -d` does not rebuild an existing `image-gen:local`, so a source update silently kept
the old app (seen: a leftover skeleton image answered 404 for every job route). `make up` is now
`up -d --build`.

### Q-13 `fast` preset verified as 8-step LoRA at 4 steps (M0.2)
Supersedes Q-5. Phase 0 ran it on the real GPU: coherent output, 54 s cold / 14 s warm. The optional
4-step LoRA was not downloaded or measured; the pack entry stays optional.

### Q-14 `FREE_VERIFY_TIMEOUT_S` default 30 s (M0.2)
E1 measured `/free` releasing VRAM within ~2 s, so the 60 s default was lowered to 30 s.

### Q-15 Review fixes D1-D7 (t_3faa3a9a)
- D1: the foreign-queue wait honours the cancel token and emits a `waiting_backend` job event (`attempt`, `seconds_left`; 0 = wait over). Extends D-16.
- D3: `scripts/ensure-data-dirs.sh` (env, then `.env`, then compose default; same precedence as compose) runs first in `make up` and `make models`, instead of `-include .env` in the Makefile, which would let `.env` override a variable exported in the shell. Docker stays untested; README and CHANGELOG say so.
- D5: a missing OPTIONAL model (`model_missing:*`, severity warning) is no longer shown in the page banner; it stays in `/readyz`. Other warnings (low disk) still show.
- D6: the submit rate limit runs in a route class wrapper, before the multipart body is parsed.
- D7: `HEAD` is allowed on `/`, `/jobs/{id}`, `/history`, `/login`, `/healthz`, `/readyz`.

### Q-16 `Referrer-Policy: same-origin` instead of `no-referrer` (t_16a3d5ba, v0.1.1)
- **Defect.** D-25 sent `Referrer-Policy: no-referrer`. For a native `<form>` POST (not `fetch()`), the Fetch
  spec's "append a request `Origin` header" step serialises the origin as `null` when the request's referrer
  policy is `no-referrer` ([Fetch](https://fetch.spec.whatwg.org/#append-a-request-origin-header);
  [MDN Referrer-Policy, "Effect on the Origin header"](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Referrer-Policy)).
  `origin_ok()` correctly rejects `Origin: null`, so `POST /login`, `/logout`, `/history/clear` and
  `/jobs/{id}/use-as-source/{n}` returned `403 {"error":"forbidden_origin"}` in every browser. The httpx tests
  never saw it because httpx sends no `Origin` unless told to; `fetch()` flows were unaffected.
- **Decision.** `SECURITY_HEADERS["Referrer-Policy"] = "same-origin"`. Same-origin form posts then carry their real
  `Origin` (and `Referer`), while cross-origin navigations and requests still carry no `Referer`, and a cross-origin
  form post still gets `Origin: null`. Verified in Chrome 156, Firefox 159 and Playwright WebKit 27.2 (research
  t_aa21958a); the repo has no `<meta name="referrer">`, `referrerpolicy`, `target=_blank` or external URLs that
  would override or leak it. Alternatives rejected: `origin-when-cross-origin`/`strict-origin*` send more than we
  need; allowing `null` in `origin_ok()` would break CSRF protection.
- **`Origin: null` stays rejected.** Attackers produce `null` with sandboxed iframes and cross-origin redirect
  chains (OWASP CSRF cheat sheet: do not allowlist `null`). `origin_ok()` is unchanged; the CSRF token,
  `SameSite=Strict` and CSP `form-action 'self'` still apply.
- **Consequence.** Same-origin requests now carry the full path and query in `Referer` (stays on the app's own
  origin; visible in the app's or proxy's access logs). Behind a reverse proxy, `Host`/`X-Forwarded-Host` must
  match the browser's origin (see `TRUSTED_PROXIES`), or the Origin check fails for a different reason.
- **Pinned by** `tests/integration/test_security.py` (header value on HTML and JSON responses, `Origin: null` -> 403
  on `/login`, `/logout`, `/history/clear`, real same-origin `Origin` accepted) and the native-form browser tests
  in `tests/e2e/`. Supersedes the `Referrer-Policy` part of D-25.

### Q-17 Podman is the only supported container engine (v0.1.0)
- **Decision:** the project targets rootless Podman with `podman-compose` only. `compose.yaml` itself
  carries the CDI GPU device (`nvidia.com/gpu=all`) and `userns_mode: keep-id`; the Docker
  `deploy:` GPU block, `host.docker.internal:host-gateway` and `compose.podman.yaml` are removed.
  Host services are reached as `host.containers.internal`, which Podman adds by itself.
- **Why:** Docker was never run end to end (only validated), and carrying two GPU syntaxes plus an
  override file made the Podman path, the one actually used, the harder one to set up.
- **Kept on purpose:** the build file stays `Dockerfile` (Dependabot only reads that name and keeps
  the digest-pinned base images fresh); `BUILDAH_FORMAT=docker` / `--format docker` is the image
  *format*, needed because the OCI format drops `HEALTHCHECK`; `docker.io/...` is a registry name.
- `make` calls `podman-compose` directly: `podman compose` hands off to docker-compose when that is
  installed. CI validates the compose files with a pinned `podman-compose` and builds and
  smoke-tests the image with `podman`; the release builds and pushes it with `podman`.
