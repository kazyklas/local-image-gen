"""App factory. State lives on `app.state`; there is no module-level mutable state."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from image_gen import __version__
from image_gen.api.limits import BodyLimitMiddleware
from image_gen.api.metrics import Metrics, MetricsMiddleware
from image_gen.api.metrics import router as metrics_router
from image_gen.api.middleware import RequestIdMiddleware
from image_gen.api.ratelimit import RateLimiter
from image_gen.api.readiness import Readiness
from image_gen.api.routes_health import router as health_router
from image_gen.api.routes_jobs import error_response
from image_gen.api.routes_jobs import router as jobs_router
from image_gen.api.security import Identity, SecurityMiddleware, csrf_guard
from image_gen.backends.base import Backend
from image_gen.backends.factory import build_backend
from image_gen.backends.restarter import ComfyRestarter
from image_gen.config import Settings
from image_gen.errors import ImageGenError
from image_gen.jobs.queue import JobManager
from image_gen.logging import configure_logging
from image_gen.models_manifest import load_manifest
from image_gen.presets import load_presets
from image_gen.storage.store import JobStore
from image_gen.web.routes import error_page, friendly, mount_web, wants_html
from image_gen.web.routes_auth import router as auth_router

log = logging.getLogger("image_gen.app")


def create_app(settings: Settings | None = None, backend: Backend | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level, settings.log_format, settings.secrets())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0))
        active = backend or build_backend(settings, client)
        app.state.settings = settings
        app.state.backend = active
        app.state.readiness = Readiness(active, settings.data_dir, settings.min_free_disk_gb)
        restarter: ComfyRestarter | None = None
        if settings.isolation == "restart" and settings.container_socket:

            async def comfy_ready() -> bool:
                return (await active.check()).ok

            restarter = ComfyRestarter.from_socket(
                settings.container_socket, settings.comfy_container_name, comfy_ready
            )
        presets = load_presets(settings.presets_path)
        app.state.presets = presets
        app.state.manifest = load_manifest(settings.models_manifest_path)
        manager: JobManager | None = None
        metrics: Metrics | None = app.state.metrics
        try:
            manager = JobManager(
                JobStore(settings.data_dir, __version__),
                active,
                settings,
                presets,
                ollama_client=client if settings.ollama_url else None,
                restarter=restarter,
                on_finished=metrics.job_finished if metrics is not None else None,
            )
            app.state.queue_depth = manager.queue_depth
            await manager.start()
        except OSError as exc:
            # Do not crash: /readyz reports data_not_writable and job routes answer 503.
            log.error("job storage unavailable: %s", exc)
            manager = None
        app.state.jobs = manager
        try:
            yield
        finally:
            if manager is not None:
                await manager.stop()
            if restarter is not None:
                await restarter.aclose()
            await active.aclose()
            await client.aclose()

    identity = Identity(settings.effective_auth_token(), settings.trusted_proxies)
    app = FastAPI(
        title="image-gen",
        version=__version__,
        lifespan=lifespan,
        dependencies=[Depends(csrf_guard)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.identity = identity
    app.state.submit_limiter = RateLimiter(settings.rate_limit_submit_per_min)
    app.state.login_limiter = RateLimiter(10)
    app.state.queue_depth = lambda: 0
    app.state.metrics = None

    @app.exception_handler(ImageGenError)
    async def handle_app_error(request: Request, exc: ImageGenError) -> Response:
        json_response = error_response(exc)
        if wants_html(request):
            return error_page(
                request, json_response.status_code, friendly(json_response.status_code, exc)
            )
        return json_response

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if wants_html(request):
            return error_page(request, exc.status_code, friendly(exc.status_code))
        return JSONResponse(
            {"error": "http_error", "message": str(exc.detail)}, status_code=exc.status_code
        )

    app.include_router(health_router)
    app.include_router(jobs_router)
    app.include_router(auth_router)
    if settings.metrics_enabled:
        app.include_router(metrics_router)
    mount_web(app)
    if settings.metrics_enabled:
        app.state.metrics = Metrics(
            presets=load_presets(settings.presets_path).presets,
            backend=settings.backend,
            queue_depth=lambda: app.state.queue_depth(),
        )
    # Outermost last: metrics > request id/logging > security (headers, auth, Origin) > limits.
    app.add_middleware(BodyLimitMiddleware, max_upload_bytes=settings.max_upload_bytes)
    app.add_middleware(SecurityMiddleware, identity=identity)
    app.add_middleware(RequestIdMiddleware)
    if app.state.metrics is not None:  # outermost: counts rejected requests too
        app.add_middleware(MetricsMiddleware, metrics=app.state.metrics)
    return app
