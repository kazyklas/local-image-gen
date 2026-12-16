"""Authentication (D-23), CSRF (D-24) and security headers (D-25).

Pure ASGI (no BaseHTTPMiddleware). Nothing here logs, echoes or stores the token itself:
the login cookie holds an HMAC *derived* from it, so it cannot be turned back into the token.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
from collections.abc import Sequence
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from image_gen.errors import Forbidden, Unauthorized

AUTH_COOKIE = "ig_auth"
SESSION_COOKIE = "ig_sid"
CSRF_HEADER = "x-csrf-token"
CSRF_FIELD = "csrf_token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Reachable without credentials: container health probes and the assets the login page needs.
PUBLIC_EXACT = frozenset({"/healthz", "/readyz", "/login", "/csrf"})
PUBLIC_PREFIXES = ("/static/",)

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def parse_networks(
    spec: str | None,
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in (spec or "").split(","):
        if part.strip():
            networks.append(ipaddress.ip_network(part.strip(), strict=False))
    return networks


class Identity:
    """Everything the security layer derives from the configuration: no module state."""

    def __init__(self, token: str | None, trusted_proxies: str | None) -> None:
        self.token = token
        self._networks = parse_networks(trusted_proxies)
        if token:
            self.auth_cookie_value = hmac.new(
                token.encode(), b"image-gen/auth-cookie/v1", hashlib.sha256
            ).hexdigest()
            self._csrf_key = hmac.new(
                token.encode(), b"image-gen/csrf-key/v1", hashlib.sha256
            ).digest()
        else:
            self.auth_cookie_value = ""
            self._csrf_key = secrets.token_bytes(32)  # per process; tokens die with a restart

    # ------------------------------------------------------------------ proxies
    def is_trusted(self, address: str | None) -> bool:
        if not address or not self._networks:
            return False
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        return any(ip in net for net in self._networks)

    def client_ip(self, scope: Scope) -> str:
        peer = (scope.get("client") or ("unknown", 0))[0]
        if not self.is_trusted(peer):
            return str(peer)
        forwarded = Headers(scope=scope).get("x-forwarded-for", "")
        chain = [p.strip() for p in forwarded.split(",") if p.strip()]
        for candidate in reversed(chain):  # right-most address that is not one of our proxies
            if not self.is_trusted(candidate):
                return candidate
        return chain[0] if chain else str(peer)

    def scheme(self, scope: Scope) -> str:
        peer = (scope.get("client") or (None, 0))[0]
        if self.is_trusted(peer):
            proto = Headers(scope=scope).get("x-forwarded-proto", "")
            if proto in {"http", "https"}:
                return proto
        return str(scope.get("scheme", "http"))

    def host(self, scope: Scope) -> str:
        headers = Headers(scope=scope)
        peer = (scope.get("client") or (None, 0))[0]
        if self.is_trusted(peer) and headers.get("x-forwarded-host"):
            return headers["x-forwarded-host"].split(",")[0].strip().lower()
        return headers.get("host", "").lower()

    # --------------------------------------------------------------------- auth
    def token_matches(self, candidate: str) -> bool:
        return self.token is not None and hmac.compare_digest(
            candidate.encode(), self.token.encode()
        )

    def authorised(self, headers: Headers, cookies: dict[str, str]) -> tuple[bool, bool]:
        """(authorised, via_bearer). Always True when no token is configured."""
        if not self.token:
            return True, False
        scheme, _, value = headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and self.token_matches(value.strip()):
            return True, True
        cookie = cookies.get(AUTH_COOKIE, "")
        if cookie and hmac.compare_digest(cookie.encode(), self.auth_cookie_value.encode()):
            return True, False
        return False, False

    # --------------------------------------------------------------------- csrf
    def csrf_token(self, session_id: str) -> str:
        return hmac.new(self._csrf_key, session_id.encode(), hashlib.sha256).hexdigest()[:40]

    def csrf_valid(self, session_id: str, candidate: str | None) -> bool:
        return bool(session_id and candidate) and hmac.compare_digest(
            (candidate or "").encode(), self.csrf_token(session_id).encode()
        )


def parse_cookies(headers: Headers) -> dict[str, str]:
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(headers.get("cookie", ""))
    except Exception:  # malformed cookie header: treat as no cookies
        return {}
    return {name: morsel.value for name, morsel in jar.items()}


def wants_html_scope(headers: Headers) -> bool:
    accept = headers.get("accept", "")
    return "text/html" in accept and "application/json" not in accept


def origin_ok(identity: Identity, scope: Scope, headers: Headers) -> bool:
    """Browsers send `Origin` on cross-origin POSTs; it must name this very host."""
    origin = headers.get("origin")
    if origin is None:
        return True  # non-browser client; the CSRF token still has to be right
    if origin == "null":
        return False
    return urlsplit(origin).netloc.lower() == identity.host(scope)


def cookie_header(name: str, value: str, *, secure: bool, max_age: int | None = None) -> str:
    parts = [f"{name}={value}", "Path=/", "HttpOnly", "SameSite=Strict"]
    if secure:
        parts.append("Secure")
    if max_age is not None:
        parts.append(f"Max-Age={max_age}")
    return "; ".join(parts)


class SecurityMiddleware:
    """Headers on every response, session cookie, Origin check and token authentication."""

    def __init__(self, app: ASGIApp, identity: Identity) -> None:
        self.app = app
        self.identity = identity

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        identity = self.identity
        headers = Headers(scope=scope)
        cookies = parse_cookies(headers)
        secure = identity.scheme(scope) == "https"
        session_id = cookies.get(SESSION_COOKIE, "")
        new_cookies: list[str] = []
        if not (8 <= len(session_id) <= 64 and session_id.isalnum()):
            session_id = secrets.token_hex(16)
            new_cookies.append(cookie_header(SESSION_COOKIE, session_id, secure=secure))
        state = scope.setdefault("state", {})
        state["csrf_token"] = identity.csrf_token(session_id)
        state["session_id"] = session_id
        state["client_ip"] = identity.client_ip(scope)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    out[name] = value
                for value in new_cookies:
                    out.append("Set-Cookie", value)
            await send(message)

        method = scope["method"]
        path = scope["path"]
        if method not in SAFE_METHODS and not origin_ok(identity, scope, headers):
            await self._reject(scope, receive, send_wrapper, 403, "forbidden_origin")
            return
        public = path in PUBLIC_EXACT or path.startswith(PUBLIC_PREFIXES)
        ok, via_bearer = identity.authorised(headers, cookies)
        state["via_bearer"] = via_bearer
        if not ok and not public:
            await self._deny(scope, receive, send_wrapper, headers)
            return
        await self.app(scope, receive, send_wrapper)

    async def _deny(self, scope: Scope, receive: Receive, send: Send, headers: Headers) -> None:
        if scope["method"] == "GET" and wants_html_scope(headers):
            query = scope.get("query_string", b"").decode("latin-1")
            target = scope["path"] + (f"?{query}" if query else "")
            response: Any = RedirectResponse(f"/login?next={quote(target, safe='')}", 303)
        else:
            response = JSONResponse(
                {"error": "unauthorized", "message": Unauthorized.default_message()},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="image-gen"'},
            )
        await response(scope, receive, send)

    async def _reject(
        self, scope: Scope, receive: Receive, send: Send, status: int, code: str
    ) -> None:
        await JSONResponse(
            {"error": code, "message": Forbidden.default_message()}, status_code=status
        )(scope, receive, send)


async def csrf_guard(request: Request) -> None:
    """Global dependency: unsafe methods need the per-session token (header or form field).

    Requests authenticated with a Bearer header carry no ambient browser credentials, so they
    are exempt.
    """
    if request.method in SAFE_METHODS or request.state.via_bearer:
        return
    identity: Identity = request.app.state.identity
    candidate = request.headers.get(CSRF_HEADER)
    if candidate is None and "form" in request.headers.get("content-type", ""):
        form = await request.form()
        value = form.get(CSRF_FIELD)
        candidate = value if isinstance(value, str) else None
    if not identity.csrf_valid(request.state.session_id, candidate):
        raise Forbidden()


def safe_next(target: str | None) -> str:
    """Only same-site relative paths: blocks `//evil.example` and `https://evil.example`."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return "/"


__all__: Sequence[str] = [
    "AUTH_COOKIE",
    "CSP",
    "Forbidden",
    "Identity",
    "SecurityMiddleware",
    "Unauthorized",
    "cookie_header",
    "csrf_guard",
    "safe_next",
]
