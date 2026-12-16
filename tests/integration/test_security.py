"""Auth (D-23), CSRF (D-24), headers (D-25), rate limit (D-26)."""

from __future__ import annotations

import hmac
import logging
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from helpers import FINISHED, png
from image_gen.api.app import create_app
from image_gen.api.ratelimit import RateLimiter
from image_gen.backends.mock import MockBackend
from image_gen.config import Settings
from image_gen.errors import RateLimited

TOKEN = "s3cret-Token-Value-123"
HTML = {"accept": "text/html"}
JSON = {"accept": "application/json"}


@pytest.fixture
def make_app(tmp_path: Path) -> Callable[..., AsyncIterator[httpx.AsyncClient]]:
    async def factory(
        *, client_addr: tuple[str, int] = ("127.0.0.1", 5000), **overrides: Any
    ) -> AsyncIterator[httpx.AsyncClient]:
        values: dict[str, Any] = {"data_dir": tmp_path / "data", "backend": "mock"}
        values.update(overrides)
        app = create_app(
            Settings(_env_file=None, log_format="text", **values), backend=MockBackend()
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, client=client_addr)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                yield client

    return factory


async def csrf_token(client: httpx.AsyncClient) -> str:
    return str((await client.get("/csrf")).json()["csrf_token"])


def upload(prompt: str = "x") -> dict[str, Any]:
    return {"data": {"prompt": prompt}, "files": {"image": ("p.png", png(), "image/png")}}


# ------------------------------------------------------------------- headers
async def test_security_headers_on_every_kind_of_response(make_app: Any) -> None:
    async for c in make_app():
        responses = [
            await c.get("/", headers=HTML),
            await c.get("/healthz"),
            await c.get("/nope", headers=HTML),
            await c.get("/static/css/tokens.css"),
            await c.get("/jobs/zzz/state", headers=JSON),
            await c.post("/jobs", headers=JSON, **upload()),  # 403: no token
        ]
        assert [r.status_code for r in responses] == [200, 200, 404, 200, 404, 403]
        for r in responses:
            assert "default-src 'self'" in r.headers["content-security-policy"], r.url
            assert "script-src 'self'" in r.headers["content-security-policy"]
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
            assert r.headers["x-content-type-options"] == "nosniff"
            assert r.headers["referrer-policy"] == "same-origin"
            assert r.headers["x-frame-options"] == "DENY"


async def test_no_inline_script_or_style_anywhere_in_html(make_app: Any) -> None:
    async for c in make_app():
        for path in ("/", "/history", "/login"):
            html = (await c.get(path, headers=HTML)).text
            scripts = re.findall(r"<script\b([^>]*)>", html)
            for attrs in scripts:
                assert "src=" in attrs or "application/json" in attrs, (path, attrs)
            assert "<style" not in html and ' style="' not in html
            assert not re.search(r"\son\w+=", html)


# --------------------------------------------------------------------- auth
async def test_open_access_without_a_token(make_app: Any) -> None:
    async for c in make_app():
        assert (await c.get("/jobs", headers=JSON)).status_code == 200
        assert (await c.get("/login", headers=HTML, follow_redirects=False)).status_code == 303


async def test_unauthenticated_requests_are_refused(make_app: Any) -> None:
    async for c in make_app(auth_token=TOKEN):
        page = await c.get("/history?page=2", headers=HTML)
        assert page.status_code == 303
        assert page.headers["location"] == "/login?next=%2Fhistory%3Fpage%3D2"
        api = await c.get("/jobs", headers=JSON)
        assert api.status_code == 401
        assert api.headers["www-authenticate"].startswith("Bearer")
        assert (await c.post("/jobs", headers=JSON, **upload())).status_code in {401, 403}
        assert (await c.get("/jobs/x/files/source", headers=JSON)).status_code == 401


async def test_health_probes_and_login_assets_stay_public(make_app: Any) -> None:
    async for c in make_app(auth_token=TOKEN):
        for path in ("/healthz", "/readyz", "/static/css/base.css", "/static/js/app.js"):
            assert (await c.get(path)).status_code in {200, 503}, path
        assert (await c.get("/login", headers=HTML)).status_code == 200


async def test_bearer_header_works_and_wrong_ones_do_not(make_app: Any) -> None:
    async for c in make_app(auth_token=TOKEN):
        ok = await c.get("/jobs", headers={"authorization": f"Bearer {TOKEN}"})
        assert ok.status_code == 200
        for bad in (f"Bearer {TOKEN}x", "Bearer ", "Bearer", TOKEN, f"Basic {TOKEN}"):
            r = await c.get("/jobs", headers={"authorization": bad})
            assert r.status_code == 401, bad


async def test_bearer_requests_do_not_need_a_csrf_token(make_app: Any) -> None:
    async for c in make_app(auth_token=TOKEN):
        r = await c.post(
            "/jobs", headers={"authorization": f"Bearer {TOKEN}", **JSON}, **upload("api call")
        )
        assert r.status_code == 303


async def test_login_cookie_flow_and_logout(make_app: Any) -> None:
    async for c in make_app(auth_token=TOKEN):
        token = await csrf_token(c)
        wrong = await c.post("/login", data={"token": "nope", "csrf_token": token})
        assert wrong.status_code == 401
        assert "not correct" in wrong.text
        assert "ig_auth" not in wrong.headers.get("set-cookie", "")

        ok = await c.post("/login", data={"token": TOKEN, "csrf_token": token, "next": "/history"})
        assert ok.status_code == 303 and ok.headers["location"] == "/history"
        cookie = ok.headers["set-cookie"]
        assert "ig_auth=" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
        assert "Secure" not in cookie  # plain http, no trusted proxy
        assert TOKEN not in cookie  # the cookie holds a derived value, never the token
        assert (await c.get("/history", headers=HTML)).status_code == 200

        out = await c.post("/logout", data={"csrf_token": token})
        assert out.status_code == 303 and "Max-Age=0" in out.headers["set-cookie"]
        c.cookies.delete("ig_auth")
        assert (await c.get("/history", headers=HTML)).status_code == 303


async def test_cookie_is_secure_only_behind_a_trusted_https_proxy(make_app: Any) -> None:
    headers = {"x-forwarded-proto": "https"}
    async for c in make_app(auth_token=TOKEN, trusted_proxies="127.0.0.1"):
        token = (await c.get("/csrf", headers=headers)).json()["csrf_token"]
        r = await c.post(
            "/login",
            data={"token": TOKEN, "csrf_token": token},
            headers={**headers, "origin": "http://t"},
        )
        assert "Secure" in r.headers["set-cookie"]
    async for c in make_app(auth_token=TOKEN):  # header from an untrusted peer is ignored
        token = (await c.get("/csrf", headers=headers)).json()["csrf_token"]
        r = await c.post("/login", data={"token": TOKEN, "csrf_token": token}, headers=headers)
        assert "Secure" not in r.headers["set-cookie"]


@pytest.mark.parametrize(
    "target", ["//evil.example", "https://evil.example/x", "/\\evil.example", ""]
)
async def test_login_redirect_cannot_leave_the_site(make_app: Any, target: str) -> None:
    async for c in make_app(auth_token=TOKEN):
        token = await csrf_token(c)
        r = await c.post("/login", data={"token": TOKEN, "csrf_token": token, "next": target})
        assert r.headers["location"] == "/"


async def test_login_attempts_are_rate_limited(make_app: Any) -> None:
    async for c in make_app(auth_token=TOKEN):
        token = await csrf_token(c)
        codes = [
            (await c.post("/login", data={"token": f"guess{i}", "csrf_token": token})).status_code
            for i in range(12)
        ]
        assert codes[:10] == [401] * 10
        assert codes[10:] == [429, 429]


async def test_token_is_compared_in_constant_time(
    make_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        calls.append((a, b))
        return bool(real(a, b))

    monkeypatch.setattr(hmac, "compare_digest", spy)
    async for c in make_app(auth_token=TOKEN):
        await c.get("/jobs", headers={"authorization": "Bearer wrong"})
    assert any(a == b"wrong" and b == TOKEN.encode() for a, b in calls)


async def test_token_never_appears_in_logs_or_responses(
    make_app: Any, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    caplog.set_level(logging.DEBUG)
    logging.getLogger("image_gen").propagate = True
    seen: list[str] = []
    async for c in make_app(auth_token=TOKEN):
        token = await csrf_token(c)
        for r in (
            await c.get("/jobs", headers={"authorization": f"Bearer {TOKEN}"}),
            await c.post("/login", data={"token": TOKEN, "csrf_token": token}),
            await c.get("/", headers=HTML),
            await c.get("/jobs", headers={"authorization": "Bearer wrong"}),
        ):
            seen.append(r.text + str(dict(r.headers)) + str(r.url))
    assert TOKEN not in "\n".join(seen)
    assert TOKEN not in caplog.text
    assert TOKEN not in str(Settings(_env_file=None, auth_token=TOKEN).model_dump())  # SecretStr


async def test_token_file_is_supported_and_wins(make_app: Any, tmp_path: Path) -> None:
    secret = tmp_path / "token"
    secret.write_text("from-file-token-1\n")
    async for c in make_app(auth_token="env-token-ignored-1", auth_token_file=secret):
        assert (
            await c.get("/jobs", headers={"authorization": "Bearer from-file-token-1"})
        ).status_code == 200
        assert (
            await c.get("/jobs", headers={"authorization": "Bearer env-token-ignored-1"})
        ).status_code == 401


# --------------------------------------------------------------------- csrf
async def test_post_without_token_or_with_a_wrong_one_is_403(make_app: Any) -> None:
    async for c in make_app():
        await c.get("/csrf")  # session cookie only
        assert (await c.post("/jobs", headers=JSON, **upload())).status_code == 403
        bad = await c.post("/jobs", headers={"x-csrf-token": "0" * 40, **JSON}, **upload())
        assert bad.status_code == 403
        assert bad.json()["error"] == "forbidden"
        assert (await c.get("/jobs", headers=JSON)).json()["items"] == []  # nothing was created


async def test_a_token_from_another_session_is_rejected(make_app: Any) -> None:
    foreign = ""
    async for other in make_app():
        foreign = await csrf_token(other)
    async for c in make_app():
        await c.get("/csrf")
        r = await c.post("/jobs", headers={"x-csrf-token": foreign, **JSON}, **upload())
        assert r.status_code == 403


async def test_token_in_a_form_field_is_enough(make_app: Any) -> None:
    async for c in make_app():
        token = await csrf_token(c)
        r = await c.post(
            "/history/clear", data={"days": "1", "confirm": "yes", "csrf_token": token}
        )
        assert r.status_code == 303
        no = await c.post("/history/clear", data={"days": "1", "confirm": "yes"})
        assert no.status_code == 403


async def test_multipart_upload_with_a_form_field_token(make_app: Any) -> None:
    async for c in make_app():
        token = await csrf_token(c)
        payload = upload("no-js form")
        payload["data"]["csrf_token"] = token
        r = await c.post("/jobs", **payload)
        assert r.status_code == 303


@pytest.mark.parametrize("origin", ["http://evil.example", "null", "http://t.evil.example"])
async def test_foreign_origin_is_403_even_with_a_valid_token(make_app: Any, origin: str) -> None:
    async for c in make_app():
        token = await csrf_token(c)
        r = await c.post(
            "/jobs", headers={"x-csrf-token": token, "origin": origin, **JSON}, **upload()
        )
        assert r.status_code == 403, origin
        assert r.json()["error"] == "forbidden_origin"


async def test_same_origin_post_with_token_works(make_app: Any) -> None:
    async for c in make_app():
        token = await csrf_token(c)
        r = await c.post(
            "/jobs", headers={"x-csrf-token": token, "origin": "http://t", **JSON}, **upload()
        )
        assert r.status_code == 303


# ------------------------------------------- Referrer-Policy vs native form POSTs
# `no-referrer` makes browsers send `Origin: null` on native <form> POSTs (Fetch spec, MDN
# "Referrer-Policy"), which origin_ok() rightly rejects. `same-origin` keeps the real Origin on
# same-origin posts and still sends nothing cross-origin. docs/DECISIONS.md Q-16.
async def test_referrer_policy_is_same_origin_on_html_and_json(make_app: Any) -> None:
    async for c in make_app():
        html = await c.get("/", headers=HTML)
        api = await c.get("/jobs", headers=JSON)
        assert html.headers["content-type"].startswith("text/html")
        assert api.headers["content-type"].startswith("application/json")
        for r in (html, api):
            assert r.headers["referrer-policy"] == "same-origin", r.url


async def test_referrer_policy_never_weakens_to_a_value_that_leaks_or_nulls_origin(
    make_app: Any,
) -> None:
    from image_gen.api.security import SECURITY_HEADERS

    assert SECURITY_HEADERS["Referrer-Policy"] == "same-origin"
    async for c in make_app(auth_token=TOKEN):
        for r in (
            await c.get("/login", headers=HTML),  # public page with a native form
            await c.get("/jobs", headers=JSON),  # 401 error response
            await c.get("/nope", headers=HTML),  # 303 / 404 paths
        ):
            assert r.headers["referrer-policy"] == "same-origin", r.url


@pytest.mark.parametrize("path", ["/login", "/logout", "/history/clear"])
async def test_native_form_post_with_origin_null_is_still_403(make_app: Any, path: str) -> None:
    async for c in make_app(auth_token=TOKEN):
        token = await csrf_token(c)
        r = await c.post(
            path, data={"token": TOKEN, "csrf_token": token}, headers={"origin": "null", **JSON}
        )
        assert r.status_code == 403, path
        assert r.json()["error"] == "forbidden_origin"
        assert "ig_auth" not in r.headers.get("set-cookie", "")


async def test_login_post_with_the_real_same_origin_is_accepted(make_app: Any) -> None:
    async for c in make_app(auth_token=TOKEN):
        token = await csrf_token(c)
        r = await c.post(
            "/login",
            data={"token": TOKEN, "csrf_token": token, "next": "/history"},
            headers={"origin": "http://t", "referer": "http://t/login", **HTML},
        )
        assert r.status_code == 303 and r.headers["location"] == "/history"
        assert "ig_auth=" in r.headers["set-cookie"]


async def test_logout_and_history_clear_accept_the_real_same_origin(make_app: Any) -> None:
    async for c in make_app(auth_token=TOKEN):
        token = await csrf_token(c)
        form = {"token": TOKEN, "csrf_token": token}
        same = {"origin": "http://t", **HTML}
        assert (await c.post("/login", data=form, headers=same)).status_code == 303
        clear_form = {"days": "30", "confirm": "yes", "csrf_token": token}
        cleared = await c.post("/history/clear", data=clear_form, headers=same)
        assert cleared.status_code == 303 and cleared.headers["location"].startswith("/history")
        out = await c.post("/logout", data=form, headers=same)
        assert out.status_code == 303 and out.headers["location"] == "/login"


async def test_get_requests_never_change_state_or_need_a_token(make_app: Any) -> None:
    async for c in make_app():
        for path in ("/", "/history", "/jobs", "/readyz", "/healthz"):
            assert (await c.get(path, headers={"origin": "http://evil.example"})).status_code in {
                200,
                503,
            }


# ---------------------------------------------------------------- rate limit
def test_token_bucket_math_with_a_fake_clock() -> None:
    now = [0.0]
    limiter = RateLimiter(10, clock=lambda: now[0])
    for _ in range(10):
        limiter.check("a")
    with pytest.raises(RateLimited) as exc:
        limiter.check("a")
    assert exc.value.retry_after == 6
    limiter.check("b")  # other clients are independent
    now[0] = 6.0
    limiter.check("a")  # one token refilled
    with pytest.raises(RateLimited):
        limiter.check("a")
    now[0] = 600.0
    for _ in range(10):  # never more than the burst capacity
        limiter.check("a")
    with pytest.raises(RateLimited):
        limiter.check("a")


def test_rate_limiter_memory_is_bounded() -> None:
    limiter = RateLimiter(10)
    for i in range(RateLimiter.MAX_KEYS + 500):
        limiter.check(f"client-{i}")
    assert len(limiter._buckets) <= RateLimiter.MAX_KEYS


async def test_eleventh_submit_in_a_minute_is_429_with_retry_after(make_app: Any) -> None:
    async for c in make_app():
        token = await csrf_token(c)
        headers = {"x-csrf-token": token, **JSON}
        codes = [
            (await c.post("/jobs", headers=headers, **upload())).status_code for _ in range(11)
        ]
        assert codes == [303] * 10 + [429]
        last = await c.post("/jobs", headers=headers, **upload())
        assert last.status_code == 429
        assert int(last.headers["retry-after"]) >= 1
        assert last.json()["error"] == "rate_limited"
        # reading is never throttled
        assert (await c.get("/jobs", headers=JSON)).status_code == 200


async def test_forwarded_for_is_ignored_unless_the_proxy_is_trusted(make_app: Any) -> None:
    async def burst(c: httpx.AsyncClient) -> list[int]:
        token = await csrf_token(c)
        out = []
        for i in range(12):
            h = {"x-csrf-token": token, "x-forwarded-for": f"203.0.113.{i}", **JSON}
            out.append((await c.post("/jobs", headers=h, **upload())).status_code)
        return out

    async for c in make_app():  # spoofed header must not give a fresh bucket
        assert (await burst(c)).count(429) == 2
    async for c in make_app(trusted_proxies="127.0.0.1"):  # now each forwarded client is separate
        assert (await burst(c)).count(429) == 0


async def test_rate_limit_setting_is_honoured(make_app: Any) -> None:
    async for c in make_app(rate_limit_submit_per_min=2):
        token = await csrf_token(c)
        headers = {"x-csrf-token": token, **JSON}
        codes = [(await c.post("/jobs", headers=headers, **upload())).status_code for _ in range(3)]
        assert codes == [303, 303, 429]
        assert FINISHED  # keep the shared import used


# ------------------------------------------------------------ path fuzzing
FUZZ = [
    "../../etc/passwd",
    "..%2f..%2fetc%2fpasswd",
    "source%2F..%2F..%2Fx",
    "result-6",
    "thumb-0",
    "result-1.png",
    "%00",
    "source%00.png",
    "a" * 5000,
    "%2e%2e",
    "%2e",
    "result-1%2F..%2Fsource",
    "SOURCE",
    "result-\u0661",
    "\\..\\..\\windows",
    "result-1%0A",
    "meta.json",
    "job.json",
    "source.png",
    "thumb-source.webp",
]


async def test_user_supplied_ids_and_names_never_reach_the_filesystem(make_app: Any) -> None:
    async for c in make_app():
        token = await csrf_token(c)
        job_id = (
            (await c.post("/jobs", headers={"x-csrf-token": token, **JSON}, **upload()))
            .headers["location"]
            .rsplit("/", 1)[-1]
        )
        for _ in range(100):
            if (await c.get(f"/jobs/{job_id}/state")).json()["status"] in FINISHED:
                break
        for name in FUZZ:
            r = await c.get(f"/jobs/{job_id}/files/{name}", headers=JSON)
            assert r.status_code in {404, 400, 422}, (name, r.status_code)
            bad_id = await c.get(f"/jobs/{name}/state", headers=JSON)
            assert bad_id.status_code in {404, 400, 405, 422}, (name, bad_id.status_code)
            assert "root:" not in r.text and "root:" not in bad_id.text


async def test_downloads_carry_the_allow_listed_type_and_nosniff(make_app: Any) -> None:
    async for c in make_app():
        token = await csrf_token(c)
        job_id = (
            (await c.post("/jobs", headers={"x-csrf-token": token, **JSON}, **upload()))
            .headers["location"]
            .rsplit("/", 1)[-1]
        )
        for _ in range(100):
            if (await c.get(f"/jobs/{job_id}/state")).json()["status"] in FINISHED:
                break
        expected = {"source": "image/png", "result-1": "image/png", "thumb-1": "image/webp"}
        for name, mime in expected.items():
            r = await c.get(f"/jobs/{job_id}/files/{name}")
            assert r.headers["content-type"] == mime
            assert r.headers["x-content-type-options"] == "nosniff"
        dl = await c.get(f"/jobs/{job_id}/files/result-1?download=1")
        assert dl.headers["content-disposition"].startswith("attachment")


async def test_throttled_submit_is_answered_without_reading_the_upload(
    tmp_path: Path,
) -> None:
    """Review finding D6: the limit applies before the multipart body is read and parsed."""
    app = create_app(
        Settings(_env_file=None, log_format="text", data_dir=tmp_path / "data", backend="mock"),
        backend=MockBackend(),
    )

    async def post_jobs() -> tuple[int, int, dict[bytes, bytes]]:
        """(status, number of body chunks the app asked for, response headers)"""
        reads = 0
        status = 0
        headers: dict[bytes, bytes] = {}
        body = b"--b\r\nContent-Disposition: form-data; name=prompt\r\n\r\nx\r\n--b--\r\n"

        async def receive() -> dict[str, Any]:
            nonlocal reads
            reads += 1
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = dict(message["headers"])

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/jobs",
            "raw_path": b"/jobs",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"t"),
                (b"accept", b"application/json"),
                (b"content-type", b"multipart/form-data; boundary=b"),
                (b"content-length", str(len(body)).encode()),
            ],
            "client": ("127.0.0.1", 5000),
            "server": ("t", 80),
        }
        await app(scope, receive, send)  # type: ignore[arg-type]  # hand-built ASGI scope
        return status, reads, headers

    async with app.router.lifespan_context(app):
        for _ in range(10):
            app.state.submit_limiter.check("127.0.0.1")  # the bucket is now empty
        status, reads, headers = await post_jobs()
    assert status == 429
    assert reads == 0  # not a single body chunk was consumed or parsed
    assert int(headers[b"retry-after"]) >= 1
