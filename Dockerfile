# Multi-stage build for Podman (`make up` builds it; `BUILDAH_FORMAT=docker` keeps the HEALTHCHECK).
# The file keeps the name Dockerfile because Dependabot only reads that name, and it keeps the
# digest-pinned base images below fresh. No models are baked in: they live on a volume (see `make models`).

FROM ghcr.io/astral-sh/uv:0.13.17@sha256:8378047194bd6f361220fb1a9af9cebb3f348ae967f2c7d5997d47fc3dd64fe9 AS uv

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base
ARG PUID=1000
ARG PGID=1000
# The group id may already exist in the base image (gid 100 "users" is the NixOS default),
# so reuse it instead of failing; --non-unique tolerates a clashing uid the same way.
RUN (getent group "${PGID}" >/dev/null || groupadd --gid "${PGID}" app) \
    && useradd --non-unique --uid "${PUID}" --gid "${PGID}" --create-home --shell /usr/sbin/nologin app \
    && mkdir /data && chown "${PUID}:${PGID}" /data
COPY --from=builder /app/.venv /app/.venv
COPY presets.yaml models.json /app/
COPY workflows /app/workflows
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PRESETS_PATH=/app/presets.yaml \
    MODELS_MANIFEST_PATH=/app/models.json \
    WORKFLOW_PATH=/app/workflows/image-edit.json \
    T2I_WORKFLOW_PATH=/app/workflows/t2i.json \
    DATA_DIR=/data \
    APP_HOST=0.0.0.0 \
    APP_PORT=8765
WORKDIR /app
EXPOSE 8765

# One-shot tool image: clones the pinned ComfyUI-GGUF node and downloads the model pack.
FROM base AS bootstrap
USER root
RUN apt-get update \
    && apt-get install --yes --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
USER app
CMD ["python", "-m", "image_gen.bootstrap"]

# The application image (default target, last stage).
FROM base AS runtime
USER app
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-m", "image_gen.healthcheck"]
CMD ["python", "-m", "image_gen"]
