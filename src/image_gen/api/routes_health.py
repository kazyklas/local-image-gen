from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from image_gen import __version__

router = APIRouter()


@router.api_route("/healthz", methods=["GET", "HEAD"])
async def healthz() -> dict[str, str]:
    """Liveness: the process is up."""
    return {"status": "ok", "version": __version__}


@router.api_route("/readyz", methods=["GET", "HEAD"])
async def readyz(request: Request) -> JSONResponse:
    """Readiness: 200 only if every error-severity check passes, 503 + reasons otherwise."""
    report = await request.app.state.readiness.evaluate()
    return JSONResponse(report.to_json(), status_code=200 if report.ready else 503)
