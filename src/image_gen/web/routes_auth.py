"""Login, logout and the CSRF-token endpoint for scripts."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from image_gen.api.security import AUTH_COOKIE, Identity, cookie_header, safe_next
from image_gen.web.routes import PAGE_METHODS, render

router = APIRouter()
LOGIN_COOKIE_MAX_AGE = 30 * 24 * 3600


@router.api_route("/login", methods=PAGE_METHODS, response_class=HTMLResponse)
async def login_page(request: Request, next: str = "/") -> Response:
    identity: Identity = request.app.state.identity
    if not identity.token:
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", failed=False, next_url=safe_next(next))


@router.post("/login")
async def login(
    request: Request,
    token: Annotated[str, Form()],
    next: Annotated[str, Form()] = "/",
) -> Response:
    identity: Identity = request.app.state.identity
    if not identity.token:
        return RedirectResponse("/", status_code=303)
    request.app.state.login_limiter.check(request.state.client_ip)  # brute-force guard
    if not identity.token_matches(token):
        return render(request, "login.html", status_code=401, failed=True, next_url=safe_next(next))
    secure = identity.scheme(request.scope) == "https"
    response = RedirectResponse(safe_next(next), status_code=303)
    response.headers.append(
        "Set-Cookie",
        cookie_header(
            AUTH_COOKIE, identity.auth_cookie_value, secure=secure, max_age=LOGIN_COOKIE_MAX_AGE
        ),
    )
    return response


@router.post("/logout")
async def logout(request: Request) -> Response:
    identity: Identity = request.app.state.identity
    secure = identity.scheme(request.scope) == "https"
    response = RedirectResponse("/login", status_code=303)
    response.headers.append("Set-Cookie", cookie_header(AUTH_COOKIE, "", secure=secure, max_age=0))
    return response


@router.get("/csrf")
async def csrf(request: Request) -> JSONResponse:
    """For scripts: `curl -c jar /csrf`, then send the cookie jar plus `X-CSRF-Token`."""
    return JSONResponse(
        {"csrf_token": request.state.csrf_token}, headers={"Cache-Control": "no-store"}
    )
