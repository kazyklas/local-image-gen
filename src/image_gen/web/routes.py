"""Server-rendered UI (Jinja2 templates + vanilla ES modules, no build step)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import MutableHeaders

from image_gen import __version__
from image_gen.api.readiness import missing_model_files, t2i_model_files
from image_gen.api.routes_jobs import Manager
from image_gen.errors import ImageGenError, InvalidInput
from image_gen.jobs.models import ASPECT_RATIOS
from image_gen.web.strings import STRINGS, translate

WEB_DIR = Path(__file__).resolve().parent
PAGE_SIZE = 24
JS_STRING_PREFIXES = ("form.", "job.", "lightbox.")
DEFAULT_LANG = "en"

templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
router = APIRouter()
PAGE_METHODS = ["GET", "HEAD"]  # HEAD on pages: link checkers and monitors probe with it


def fmt_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def page_context(request: Request, **extra: Any) -> dict[str, Any]:
    """Variables every template needs (banners, i18n, csrf token, nav state)."""
    state = request.app.state
    settings = state.settings
    lang = DEFAULT_LANG
    token_set = settings.effective_auth_token() is not None
    context: dict[str, Any] = {
        "lang": lang,
        "t": lambda key, **kw: translate(lang, key, **kw),
        "js_strings": {k: v for k, v in STRINGS[lang].items() if k.startswith(JS_STRING_PREFIXES)},
        "version": __version__,
        "backend_name": state.backend.name,
        "csrf_token": getattr(request.state, "csrf_token", ""),
        "auth_enabled": token_set,
        "show_no_auth": (not token_set) and (not settings.is_loopback_bind),
        "report": getattr(request.state, "report", None),
        "active": "",
    }
    context.update(extra)
    return context


def render(request: Request, name: str, status_code: int = 200, **extra: Any) -> HTMLResponse:
    return templates.TemplateResponse(
        request, name, page_context(request, **extra), status_code=status_code
    )


async def with_report(request: Request) -> None:
    request.state.report = await request.app.state.readiness.evaluate()


Report = Depends(with_report)


def wants_html(request: Request) -> bool:
    accept = request.headers.get("accept", "")
    return "text/html" in accept and "application/json" not in accept


def error_page(request: Request, status: int, message: str) -> HTMLResponse:
    return render(request, "_error.html", status_code=status, status=status, message=message)


def friendly(status: int, exc: ImageGenError | None = None) -> str:
    key = f"error.{status}"
    if key in STRINGS[DEFAULT_LANG]:
        return translate(DEFAULT_LANG, key)
    return exc.user_message if exc is not None else translate(DEFAULT_LANG, "error.generic")


def form_values(request: Request, presets: Any, reuse: str | None) -> dict[str, Any]:
    settings = request.app.state.settings
    values: dict[str, Any] = {
        "prompt": "",
        "negative": "",
        "speed": presets.default,
        "attempts": 1,
        "seed": "",
        "megapixels": min(1.0, settings.max_megapixels),
        "mode": "edit",
        "aspect": "1:1",
    }
    manager = request.app.state.jobs
    if reuse and manager is not None:
        try:
            saved = manager.store.get(reuse).settings()
        except ImageGenError:
            return values
        values.update(
            prompt=saved["prompt"],
            negative=saved["negative"] or "",
            speed=saved["speed"] if saved["speed"] in presets.presets else values["speed"],
            attempts=saved["attempts"],
            seed=saved["seed"],
            megapixels=min(float(str(saved["megapixels"])), settings.max_megapixels),
        )
        if saved.get("mode") == "t2i":
            values["mode"] = "t2i"
            size = (saved.get("width"), saved.get("height"))
            values["aspect"] = next((k for k, v in ASPECT_RATIOS if v == size), values["aspect"])
    return values


@router.api_route("/", methods=PAGE_METHODS, response_class=HTMLResponse, dependencies=[Report])
async def index(
    request: Request,
    reuse: str | None = None,
    source_job: str | None = None,
    source_n: int | None = None,
) -> HTMLResponse:
    state = request.app.state
    presets = state.presets
    # Text-to-image needs model files that are optional downloads; when they are missing,
    # offer the mode disabled instead of letting the submit fail later.
    t2i_files = t2i_model_files(state.manifest, None) + [
        preset.t2i.lora.name
        for preset in presets.presets.values()
        if preset.t2i is not None and preset.t2i.lora is not None
    ]
    t2i_available = not missing_model_files(request.state.report, t2i_files)
    values = form_values(request, presets, reuse)
    if not t2i_available and values["mode"] == "t2i":
        values["mode"] = "edit"  # e.g. a reused t2i job: the mode is not available
    extra: dict[str, Any] = {
        "active": "new",
        "presets": presets.presets,
        "values": values,
        "t2i_available": t2i_available,
        "max_upload_mb": state.settings.max_upload_mb,
        "max_upload_bytes": state.settings.max_upload_bytes,
        "max_megapixels": state.settings.max_megapixels,
        "source_ref": None,
        "aspects": [k for k, _ in ASPECT_RATIOS],
    }
    manager = state.jobs
    if source_job and source_n and manager is not None:
        try:
            manager.store.resolve_file(source_job, f"result-{source_n}")
        except ImageGenError:
            pass  # unknown result: fall back to the normal upload form
        else:
            extra.update(
                source_ref=f"{source_job}:{source_n}",
                source_n=source_n,
                source_url=f"/jobs/{source_job}/files/result-{source_n}",
            )
    return render(request, "index.html", **extra)


@router.api_route(
    "/jobs/{job_id}", methods=PAGE_METHODS, response_class=HTMLResponse, dependencies=[Report]
)
async def job_page(job_id: str, manager: Manager, request: Request) -> HTMLResponse:
    return render(request, "job.html", state=manager.state(job_id))


@router.get("/jobs/{job_id}/fragment", response_class=HTMLResponse)
async def job_fragment(job_id: str, manager: Manager, request: Request) -> HTMLResponse:
    return render(request, "_job_state.html", state=manager.state(job_id))


@router.post("/jobs/{job_id}/use-as-source/{n}")
async def use_as_source(job_id: str, n: int, manager: Manager) -> RedirectResponse:
    manager.store.resolve_file(job_id, f"result-{n}")  # 404 unless that result exists
    return RedirectResponse(f"/?source_job={job_id}&source_n={n}", status_code=303)


@router.api_route(
    "/history", methods=PAGE_METHODS, response_class=HTMLResponse, dependencies=[Report]
)
async def history(
    request: Request, manager: Manager, page: int = 1, cleared: int | None = None
) -> HTMLResponse:
    page = max(1, page)
    jobs, total = manager.store.list(offset=(page - 1) * PAGE_SIZE, limit=PAGE_SIZE)
    usage = manager.store.disk_usage()
    return render(
        request,
        "history.html",
        active="history",
        items=[manager.state(j.id) for j in jobs],
        total=total,
        page=page,
        pages=max(1, math.ceil(total / PAGE_SIZE)),
        cleared=cleared,
        disk={"used": fmt_bytes(usage.jobs_bytes), "free": fmt_bytes(usage.free_bytes)},
    )


@router.post("/history/clear")
async def clear_history(
    manager: Manager,
    days: Annotated[int, Form(ge=1)],
    confirm: Annotated[str | None, Form()] = None,
) -> RedirectResponse:
    if confirm != "yes":
        raise InvalidInput("Please confirm that old jobs may be deleted permanently.")
    removed = manager.store.delete_older_than(days)
    return RedirectResponse(f"/history?cleared={removed}", status_code=303)


def mount_web(app: FastAPI) -> None:
    static = StaticFiles(directory=str(WEB_DIR / "static"))

    async def static_revalidating(scope: Any, receive: Any, send: Any) -> None:
        # Static assets carry no version in their URL, so without a Cache-Control the
        # browser may keep an old copy after a deploy. Force revalidation: unchanged
        # files still answer 304 from the ETag, so this costs one cheap round trip.
        async def send_message(message: Any) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = (
                    "public, max-age=0, must-revalidate"
                )
            await send(message)

        await static(scope, receive, send_message)

    app.mount("/static", static_revalidating, name="static")
    app.include_router(router)
