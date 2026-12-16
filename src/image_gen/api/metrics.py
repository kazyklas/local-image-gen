"""Optional Prometheus metrics (D-29). Every label value comes from a closed set.

A private registry per app instance (never the global default one), and no job id, prompt,
file name or client address is ever used as a label.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram
from prometheus_client import generate_latest as render_registry
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from image_gen.jobs.models import JobMeta

JOB_STATUSES = ("done", "partial", "failed", "cancelled", "interrupted")
ATTEMPT_STATUSES = ("done", "failed", "cancelled", "interrupted")
METHODS = ("GET", "POST", "HEAD", "OPTIONS", "PUT", "PATCH", "DELETE")
STATUS_CLASSES = ("1xx", "2xx", "3xx", "4xx", "5xx")
UNMATCHED = "unmatched"
OTHER = "other"
ATTEMPT_BUCKETS = (5, 10, 20, 40, 80, 160, 320, 640)


class Metrics:
    def __init__(
        self,
        *,
        presets: Iterable[str],
        backend: str,
        queue_depth: Callable[[], int],
    ) -> None:
        self.registry = CollectorRegistry()
        self.presets = frozenset(presets)
        self.jobs = Counter(
            "image_gen_jobs_total", "Finished jobs.", ["preset", "status"], registry=self.registry
        )
        self.attempts = Counter(
            "image_gen_attempts_total",
            "Finished attempts.",
            ["preset", "status"],
            registry=self.registry,
        )
        self.attempt_seconds = Histogram(
            "image_gen_attempt_duration_seconds",
            "Wall time of successful attempts.",
            ["preset"],
            buckets=ATTEMPT_BUCKETS,
            registry=self.registry,
        )
        self.http = Counter(
            "image_gen_http_requests_total",
            "HTTP requests by route template.",
            ["route", "method", "status_class"],
            registry=self.registry,
        )
        self.queue = Gauge(
            "image_gen_queue_depth", "Jobs waiting or running.", registry=self.registry
        )
        self.queue.set_function(lambda: float(queue_depth()))
        Gauge("image_gen_info", "Static info.", ["backend"], registry=self.registry).labels(
            backend=backend if backend in {"comfyui", "mock"} else OTHER
        ).set(1)

    # ----------------------------------------------------------------- labels
    def preset(self, name: str) -> str:
        return name if name in self.presets else OTHER

    def route(self, template: str | None) -> str:
        """Templates come from the code's own route table, never from the request path."""
        return (
            template if template and template.startswith("/") and len(template) < 100 else UNMATCHED
        )

    # ------------------------------------------------------------- recording
    def job_finished(self, meta: JobMeta) -> None:
        preset = self.preset(meta.preset.name)
        if meta.status in JOB_STATUSES:
            self.jobs.labels(preset=preset, status=meta.status).inc()
        for attempt in meta.attempts:
            if attempt.status in ATTEMPT_STATUSES:
                self.attempts.labels(preset=preset, status=attempt.status).inc()
            if attempt.status == "done" and attempt.duration_s is not None:
                self.attempt_seconds.labels(preset=preset).observe(attempt.duration_s)

    def render(self) -> bytes:
        return render_registry(self.registry)


class MetricsMiddleware:
    """Counts requests by route *template* (never by concrete path)."""

    def __init__(self, app: ASGIApp, metrics: Metrics) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            method = scope.get("method", "")
            self.metrics.http.labels(
                route=self.metrics.route(_template(scope)),
                method=method if method in METHODS else OTHER,
                status_class=f"{status // 100}xx" if 100 <= status < 600 else OTHER,
            ).inc()


def _template(scope: Scope) -> str | None:
    """The matched route's path template, e.g. `/jobs/{job_id}` (set by the router on a match)."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str):
        return path
    if str(scope.get("path", "")).startswith("/static/"):
        return "/static"  # the static mount
    return None


router = APIRouter()


@router.get("/metrics", include_in_schema=False)
async def metrics_endpoint(request: Request) -> Response:
    metrics: Metrics = request.app.state.metrics
    return Response(metrics.render(), media_type=CONTENT_TYPE_LATEST)
