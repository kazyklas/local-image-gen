"""Native HTML form submissions in a real browser (t_16a3d5ba).

Four forms in the UI are plain `<form method="post">` elements, not fetch() calls:
login, sign out, "Delete old jobs" and the lightbox's "Use as new source". The server
rejects any POST whose `Origin` is not its own host (`origin_ok`), and a browser sends
`Origin: null` on a form POST when the page was served with `Referrer-Policy: no-referrer`.
With that header every one of these forms answered `403 {"error": "forbidden_origin"}`
and nothing in the suite noticed, because the other tests only use fetch() flows and the
integration tests use httpx (no Origin header at all).

Each test therefore clicks the real control, then asserts three things:
  * the browser performed a native navigation POST (not fetch/XHR),
  * that POST carried `Origin: <the app's origin>` and was not answered with 403,
  * the resulting page state.
No fixed sleeps: everything waits on responses, URLs or locators.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from playwright.sync_api import Browser, BrowserContext, Locator, Page, Response, expect

from helpers import AuthApp

pytestmark = pytest.mark.e2e

JOB_URL = re.compile(r".*/jobs/(?P<id>[0-9a-f-]{36})$")


def submit_natively(page: Page, origin: str, path: str, control: Locator) -> Response:
    """Click `control` and return the response to the POST of the native form it submits."""

    def is_form_post(response: Response) -> bool:
        request = response.request
        return (
            request.method == "POST" and re.fullmatch(path, urlsplit(response.url).path) is not None
        )

    with page.expect_response(is_form_post) as pending:
        control.click()
    response = pending.value
    request = response.request
    assert request.is_navigation_request(), "expected a native form submission, not fetch/XHR"
    assert response.status != 403, (
        f"POST {urlsplit(response.url).path} was rejected with 403 "
        f"(Origin sent: {request.all_headers().get('origin')!r})"
    )
    assert request.all_headers().get("origin") == origin, "the browser must send the real Origin"
    return response


def make_authenticated_context(browser: Browser, app: AuthApp) -> tuple[Page, list[str]]:
    """A browser context that is already signed in.

    Signing in is only set-up here (done with httpx, which sends no Origin header); the tests
    for forms 3-5 must reach their own form, whatever happens to the login form.
    """
    with httpx.Client(base_url=app.url) as client:
        csrf = client.get("/csrf").json()["csrf_token"]
        login = client.post("/login", data={"token": app.token, "csrf_token": csrf})
        assert login.status_code == 303, login.text
        cookie = client.cookies.get("ig_auth")
    assert cookie
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    ctx.add_cookies(
        [
            {
                "name": "ig_auth",
                "value": cookie,
                "url": app.url,
                "httpOnly": True,
                "sameSite": "Strict",
            }
        ]
    )
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    return page, errors


@pytest.fixture
def signed_in(browser: Browser, auth_app: AuthApp) -> Iterator[Page]:
    page, errors = make_authenticated_context(browser, auth_app)
    yield page
    page.context.close()
    assert not errors, f"browser console/page errors: {errors}"


def generate(page: Page, app: AuthApp, sample: Path, prompt: str, n: int) -> str:
    """Create a finished job through the mock backend; returns its id."""
    page.goto(app.url)
    page.set_input_files("#image", sample)
    page.fill("#prompt", prompt)
    page.fill("#attempts", str(n))
    page.click("#submit-button")
    page.wait_for_url(JOB_URL)
    match = JOB_URL.match(page.url)
    assert match
    expect(page.locator("a[data-lightbox]")).to_have_count(n, timeout=15_000)
    expect(page.locator("#job-status .badge")).to_have_text("Done")
    return match["id"]


def backdate(app: AuthApp, job_id: str, days: int) -> None:
    """Make a job look `days` old (the app has no clock hook; meta.json is re-read per request)."""
    path = app.data_dir / "jobs" / job_id / "meta.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    meta["created_at"] = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    path.write_text(json.dumps(meta), encoding="utf-8")


def auth_cookie_present(page: Page) -> bool:
    return any(c["name"] == "ig_auth" and c["value"] for c in page.context.cookies())


# ---------------------------------------------------------------------------- 1 + 2: login
def test_login_with_a_wrong_token_shows_the_invalid_token_message(
    context: BrowserContext, auth_app: AuthApp
) -> None:
    # Own page instead of the shared `page` fixture: Chrome logs the (expected) 401 of the
    # wrong-token answer to the console, and that is the only console error allowed here.
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    page.goto(f"{auth_app.url}/login")
    page.fill("#token", "definitely-not-the-token")
    response = submit_natively(
        page, auth_app.url, "/login", page.get_by_role("button", name="Sign in")
    )

    assert response.status == 401  # the app's normal answer, not forbidden_origin
    expect(page.locator(".form-error")).to_have_text("That token is not correct.")
    expect(page).to_have_url(f"{auth_app.url}/login")
    assert not auth_cookie_present(page)
    assert all("401" in e for e in errors), errors


def test_login_with_the_right_token_opens_the_app(page: Page, auth_app: AuthApp) -> None:
    page.goto(f"{auth_app.url}/login")
    page.fill("#token", auth_app.token)
    response = submit_natively(
        page, auth_app.url, "/login", page.get_by_role("button", name="Sign in")
    )

    assert response.status == 303
    expect(page).to_have_url(f"{auth_app.url}/")
    expect(page.locator("#prompt")).to_be_visible()  # the app itself, not the login page
    expect(page.get_by_role("button", name="Sign out")).to_be_visible()
    assert auth_cookie_present(page)


# --------------------------------------------------------------------------- 3: sign out
def test_sign_out_returns_to_the_login_page_and_clears_the_session(
    signed_in: Page, auth_app: AuthApp
) -> None:
    page = signed_in
    page.goto(auth_app.url)
    expect(page.locator("#prompt")).to_be_visible()
    assert auth_cookie_present(page)

    response = submit_natively(
        page, auth_app.url, "/logout", page.get_by_role("button", name="Sign out")
    )

    assert response.status == 303
    expect(page).to_have_url(f"{auth_app.url}/login")
    expect(page.get_by_role("heading", name="Sign in")).to_be_visible()
    assert not auth_cookie_present(page)
    page.goto(auth_app.url)  # the session is really gone: the app sends us back to the login
    expect(page).to_have_url(re.compile(r"/login\?next="))


# ------------------------------------------------------------------ 4: "Delete old jobs"
def test_delete_old_jobs_removes_only_the_old_jobs_from_the_history(
    signed_in: Page, auth_app: AuthApp, sample_png: Path
) -> None:
    page = signed_in
    old_id = generate(page, auth_app, sample_png, "old job to delete xyz", 1)
    new_id = generate(page, auth_app, sample_png, "recent job to keep xyz", 1)
    backdate(auth_app, old_id, days=40)

    page.goto(f"{auth_app.url}/history")
    old_card = page.locator(f'.history-card[data-job="{old_id}"]')
    new_card = page.locator(f'.history-card[data-job="{new_id}"]')
    expect(old_card).to_be_visible()
    expect(new_card).to_be_visible()

    # the clear form lives inside the "Maintenance" details panel: open it first
    page.locator("details.maintenance summary").click()
    page.fill("#days", "30")
    page.get_by_label("I understand this permanently deletes those jobs.").check()
    response = submit_natively(
        page,
        auth_app.url,
        "/history/clear",
        page.get_by_role("button", name="Delete old jobs"),
    )

    assert response.status == 303
    expect(page).to_have_url(f"{auth_app.url}/history?cleared=1")
    expect(page.locator(".banner-ok")).to_have_text("Deleted 1 job(s).")
    expect(old_card).to_have_count(0)
    expect(new_card).to_be_visible()


# ------------------------------------------------------------- 5: lightbox "Use as new source"
def test_lightbox_use_as_new_source_sets_the_result_as_the_source_image(
    signed_in: Page, auth_app: AuthApp, sample_png: Path
) -> None:
    page = signed_in
    job_id = generate(page, auth_app, sample_png, "use as source candidate xyz", 2)

    page.locator("a[data-lightbox]").first.click()
    expect(page.locator("#lightbox")).to_be_visible()
    page.click("#lb-next")
    expect(page.locator("#lb-counter")).to_have_text("2 / 2")  # use result 2, not the default 1

    response = submit_natively(
        page,
        auth_app.url,
        rf"/jobs/{job_id}/use-as-source/2",
        page.get_by_role("button", name="Use as new source"),
    )

    assert response.status == 303
    expect(page).to_have_url(f"{auth_app.url}/?source_job={job_id}&source_n=2")
    expect(page.locator('input[name="source_ref"]')).to_have_value(f"{job_id}:2")
    preview = page.locator("#preview")
    expect(preview).to_be_visible()
    expect(preview).to_have_attribute("src", f"/jobs/{job_id}/files/result-2")
    page.wait_for_function(
        "() => { const i = document.getElementById('preview');"
        " return !!i && i.complete && i.naturalWidth > 0; }"
    )
