"""Job API: submit, state, SSE events, actions and whitelisted file downloads (IDs only)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterable, Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from fastapi.sse import EventSourceResponse, ServerSentEvent

from image_gen.api.readiness import missing_model_files, t2i_model_files
from image_gen.errors import (
    BackendBusy,
    BackendUnavailable,
    Conflict,
    Forbidden,
    ImageGenError,
    InvalidInput,
    JobNotFound,
    ModelMissing,
    QueueFull,
    RateLimited,
    Unauthorized,
)
from image_gen.jobs.models import JobSpec, ParentRef
from image_gen.jobs.queue import JobManager
from image_gen.storage.images import validate_upload

router = APIRouter()


class SubmitRateLimitedRoute(APIRoute):
    """Throttle BEFORE FastAPI reads and parses the (up to 10 MB) multipart body.

    A route-level wrapper (not a dependency, which runs after the body is parsed) so a throttled
    client costs one dictionary lookup, and the 429 goes through the normal error handlers
    (JSON or HTML page, `Retry-After`).
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def limited(request: Request) -> Response:
            request.app.state.submit_limiter.check(request.state.client_ip)
            return await handler(request)

        return limited


def manager_of(request: Request) -> JobManager:
    manager: JobManager | None = request.app.state.jobs
    if manager is None:
        raise BackendUnavailable(
            "Storage is not available: check that the data volume is writable."
        )
    return manager


Manager = Annotated[JobManager, Depends(manager_of)]


def existing_job(job_id: str, manager: Manager) -> str:
    manager.store.get(job_id)  # raises JobNotFound (404) for unknown / malformed ids
    return job_id


JobId = Annotated[str, Depends(existing_job)]


def status_for(exc: ImageGenError) -> int:
    if isinstance(exc, InvalidInput):
        return exc.status_code
    if isinstance(exc, ModelMissing):
        return 409  # the request is fine, but the install cannot serve it yet
    if isinstance(exc, JobNotFound):
        return 404
    if isinstance(exc, Conflict):
        return 409
    if isinstance(exc, QueueFull | RateLimited):
        return 429
    if isinstance(exc, Unauthorized):
        return 401
    if isinstance(exc, Forbidden):
        return 403
    if isinstance(exc, BackendUnavailable | BackendBusy):
        return 503
    return 500


def error_response(exc: ImageGenError) -> JSONResponse:
    headers: dict[str, str] | None = None
    if isinstance(exc, QueueFull):
        headers = {"Retry-After": "30"}
    elif isinstance(exc, RateLimited):
        headers = {"Retry-After": str(exc.retry_after)}
    elif isinstance(exc, Unauthorized):
        headers = {"WWW-Authenticate": 'Bearer realm="image-gen"'}
    return JSONResponse(
        {"error": exc.code, "message": exc.user_message},
        status_code=status_for(exc),
        headers=headers,
    )


def _optional_int(raw: str | None, name: str) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise InvalidInput(f"{name} must be a whole number.") from exc


def _optional_float(raw: str | None, name: str) -> float | None:
    if raw is None or not raw.strip():
        return None
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise InvalidInput(f"{name} must be a number.") from exc


async def ensure_t2i_models(request: Request, spec: JobSpec) -> None:
    """Refuse a text-to-image job whose model files are missing, before ComfyUI would have to
    fail it inside the queue. Reuses the cached readiness report, so this adds no extra
    ComfyUI query while a cached result exists."""
    state = request.app.state
    report = await state.readiness.evaluate()
    lora = spec.preset.lora  # a t2i job carries the preset's t2i LoRA (or none)
    missing = missing_model_files(
        report, t2i_model_files(state.manifest, lora.name if lora is not None else None)
    )
    if missing:
        raise ModelMissing(
            f"Text-to-image needs the model files {', '.join(missing)}, which are not installed "
            "in ComfyUI. Run `make models` for the model pack; the text-to-image files are "
            "optional downloads - see the README ('Models and licences') for how to get them."
        )


# Registered below with SubmitRateLimitedRoute (throttle before the body is parsed).
async def submit_job(
    request: Request,
    manager: Manager,
    prompt: Annotated[str, Form()],
    image: UploadFile | None = None,
    source_ref: Annotated[str | None, Form()] = None,
    negative: Annotated[str | None, Form()] = None,
    speed: Annotated[str | None, Form()] = None,
    attempts: Annotated[str | None, Form()] = None,
    seed: Annotated[str | None, Form()] = None,
    megapixels: Annotated[str | None, Form()] = None,
    mode: Annotated[str | None, Form()] = None,
    aspect: Annotated[str | None, Form()] = None,
) -> RedirectResponse:
    settings = request.app.state.settings
    mode = mode or "edit"
    parent: ParentRef | None = None
    source = None
    if mode != "t2i":
        if source_ref:  # "use as new source": a result of an earlier job
            job_id, _, n_text = source_ref.partition(":")
            if not n_text.isdigit():
                raise InvalidInput("Invalid source reference.")
            path, _ = manager.store.resolve_file(job_id, f"result-{int(n_text)}")
            data = path.read_bytes()
            parent = ParentRef(job_id=job_id, result_n=int(n_text))
        elif image is not None and image.filename:
            data = await image.read(settings.max_upload_bytes + 1)
        else:
            raise InvalidInput("Please choose an image first.")
        source = validate_upload(
            data, max_bytes=settings.max_upload_bytes, max_pixels=settings.max_pixels
        )
    spec = manager.resolve_spec(
        prompt=prompt,
        negative=negative,
        speed=speed,
        attempts=_optional_int(attempts, "Attempts") or 1,
        seed=_optional_int(seed, "Seed"),
        megapixels=_optional_float(megapixels, "Megapixels"),
        parent=parent,
        mode=mode,
        aspect=aspect,
    )
    if spec.mode == "t2i":
        await ensure_t2i_models(request, spec)
    meta = await manager.submit(spec, source)
    return RedirectResponse(f"/jobs/{meta.id}", status_code=303)


router.add_api_route(
    "/jobs", submit_job, methods=["POST"], route_class_override=SubmitRateLimitedRoute
)


@router.get("/jobs")
async def list_jobs(manager: Manager, offset: int = 0, limit: int = 24) -> dict[str, object]:
    limit = max(1, min(limit, 100))
    jobs, total = manager.store.list(offset=max(0, offset), limit=limit)
    return {"total": total, "items": [manager.state(j.id) for j in jobs]}


@router.get("/jobs/{job_id}/state")
async def job_state(job_id: JobId, manager: Manager) -> dict[str, object]:
    return manager.state(job_id)


@router.get("/jobs/{job_id}/settings")
async def job_settings(job_id: JobId, manager: Manager) -> dict[str, object]:
    return manager.store.get(job_id).settings()


@router.get("/jobs/{job_id}/events", response_class=EventSourceResponse)
async def job_events(
    job_id: JobId, manager: Manager, response: Response
) -> AsyncIterable[ServerSentEvent]:
    """SSE: a state snapshot first (so reconnects need no replay), then live events."""
    response.headers["X-Accel-Buffering"] = "no"
    response.headers["Cache-Control"] = "no-cache"
    counter = 0
    async for event in manager.subscribe(job_id):
        counter += 1
        yield ServerSentEvent(raw_data=json.dumps(event.data), event=event.type, id=str(counter))


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: JobId, manager: Manager) -> dict[str, bool]:
    return {"cancelled": await manager.cancel(job_id)}


@router.post("/jobs/{job_id}/retry")
async def retry_job(job_id: JobId, manager: Manager) -> dict[str, object]:
    await manager.retry_failed(job_id)
    return manager.state(job_id)


@router.post("/jobs/{job_id}/delete")
async def delete_job(job_id: JobId, manager: Manager) -> dict[str, bool]:
    manager.delete(job_id)
    return {"deleted": True}


@router.get("/jobs/{job_id}/files/{name}")
async def job_file(job_id: JobId, name: str, manager: Manager, download: int = 0) -> FileResponse:
    path, mime = manager.store.resolve_file(job_id, name)
    disposition = "attachment" if download else "inline"
    filename = f"image-gen-{job_id[:8]}-{name}{path.suffix}"
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
        "Content-Disposition": f'{disposition}; filename="{filename}"',
    }
    return FileResponse(path, media_type=mime, headers=headers)
