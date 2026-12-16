from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from helpers import FINISHED, png, prime_csrf
from image_gen.api.app import create_app
from image_gen.backends.mock import MockBackend, MockBehaviour
from image_gen.config import Settings
from image_gen.web.strings import STRINGS, translate

HTML = {"accept": "text/html"}


@pytest.fixture
def make_ui(tmp_path: Path) -> Callable[..., AsyncIterator[httpx.AsyncClient]]:
    async def factory(**overrides: Any) -> AsyncIterator[httpx.AsyncClient]:
        values: dict[str, Any] = {
            "data_dir": tmp_path / "data",
            "backend": "mock",
            "log_format": "text",
        }
        values.update(overrides)
        app = create_app(Settings(_env_file=None, **values), backend=MockBackend(MockBehaviour()))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                await prime_csrf(client)
                yield client

    return factory


async def make_job(client: httpx.AsyncClient, prompt: str = "add a hat", attempts: int = 2) -> str:
    r = await client.post(
        "/jobs",
        data={"prompt": prompt, "attempts": str(attempts), "speed": "balanced", "seed": "7"},
        files={"image": ("p.png", png(), "image/png")},
    )
    assert r.status_code == 303
    job_id = r.headers["location"].rsplit("/", 1)[-1]
    for _ in range(200):
        state = (await client.get(f"/jobs/{job_id}/state")).json()
        if state["status"] in FINISHED:
            return job_id
        await asyncio.sleep(0.02)
    raise AssertionError("job did not finish")


async def test_index_has_a_labelled_form(make_ui: Any) -> None:
    async for c in make_ui():
        page = await c.get("/", headers=HTML)
        assert page.status_code == 200
        html = page.text
        assert '<html lang="en">' in html
        for field in ("image", "prompt", "negative", "attempts", "seed", "megapixels"):
            assert re.search(rf'<label[^>]*for="{field}"', html), f"label for {field}"
        for speed in ("fast", "balanced", "quality"):
            assert f'value="{speed}"' in html
        assert "MOCK BACKEND" in html  # the mock banner is always shown
        assert 'href="#main"' in html  # skip link
        assert '<main id="main"' in html


async def test_measured_presets_show_their_timings(make_ui: Any) -> None:
    async for c in make_ui():
        html = (await c.get("/", headers=HTML)).text
        assert "about 14 s per image, first one about 54 s" in html  # fast
        assert "about 26 s per image, first one about 73 s" in html  # balanced
        assert "about 107 s per image, first one about 133 s" in html  # quality
        start = html.index('id="speed-field"')
        fieldset = html[start : html.index("</fieldset>", start)]
        assert "not measured yet" not in fieldset


async def test_t2i_timings_are_shown_in_text_mode_only(make_ui: Any, tmp_path: Path) -> None:
    presets = tmp_path / "presets.yaml"
    presets.write_text(
        "default: only\npresets:\n  only:\n    label: Only\n    steps: 4\n    cfg: 1.0\n"
        "    timeout_s: 60\n    measured: {seconds_cold: 50, seconds_warm: 10}\n"
        "    t2i:\n      steps: 8\n      cfg: 1.0\n      timeout_s: 600\n"
        "      measured: {seconds_cold: 41, seconds_warm: 24}\n"
    )
    async for c in make_ui(presets_path=presets):
        html = (await c.get("/", headers=HTML)).text
        start = html.index('id="speed-field"')
        fieldset = html[start : html.index("</fieldset>", start)]
        edit_note = fieldset.index('data-mode="edit"')
        t2i_note = fieldset.index('data-mode="t2i" hidden')
        assert "about 10 s per image, first one about 50 s" in fieldset[edit_note:t2i_note]
        assert "about 24 s per image, first one about 41 s" in fieldset[t2i_note:]
        assert "not measured yet" not in fieldset


async def test_unmeasured_preset_says_so(make_ui: Any, tmp_path: Path) -> None:
    presets = tmp_path / "presets.yaml"
    presets.write_text(
        "default: only\npresets:\n  only: {label: Only, steps: 4, cfg: 1.0, timeout_s: 60}\n"
    )
    async for c in make_ui(presets_path=presets):
        html = (await c.get("/", headers=HTML)).text
        start = html.index('id="speed-field"')
        fieldset = html[start : html.index("</fieldset>", start)]
        assert "not measured yet" in fieldset


async def test_job_page_renders_results_and_original(make_ui: Any) -> None:
    async for c in make_ui():
        job_id = await make_job(c, attempts=3)
        page = await c.get(f"/jobs/{job_id}", headers=HTML)
        assert page.status_code == 200
        assert page.text.count("data-lightbox") == 3
        assert f"/jobs/{job_id}/files/thumb-source" in page.text
        assert "<dialog" in page.text
        frag = await c.get(f"/jobs/{job_id}/fragment")
        assert "data-gallery" in frag.text
        assert "<html" not in frag.text  # fragment only


async def make_t2i_job(client: httpx.AsyncClient, prompt: str = "a lighthouse") -> str:
    r = await client.post(
        "/jobs",
        data={
            "prompt": prompt,
            "attempts": "1",
            "speed": "balanced",
            "seed": "9",
            "mode": "t2i",
            "aspect": "1:1",
        },
    )
    assert r.status_code == 303
    job_id = r.headers["location"].rsplit("/", 1)[-1]
    for _ in range(200):
        state = (await client.get(f"/jobs/{job_id}/state")).json()
        if state["status"] in FINISHED:
            return job_id
        await asyncio.sleep(0.02)
    raise AssertionError("job did not finish")


async def test_index_offers_the_t2i_mode(make_ui: Any) -> None:
    async for c in make_ui():
        html = (await c.get("/", headers=HTML)).text
        assert 'name="mode" value="edit"' in html
        assert 'name="mode" value="t2i"' in html
        assert 'id="aspect"' in html
        assert "<option" in html and "16:9" in html


async def test_t2i_job_page_and_history_have_no_original(make_ui: Any) -> None:
    async for c in make_ui():
        job_id = await make_t2i_job(c)
        page = await c.get(f"/jobs/{job_id}", headers=HTML)
        assert page.status_code == 200
        assert "thumb-source" not in page.text  # no original to show or compare
        assert "data-source" not in page.text  # lightbox cannot offer the compare
        history = await c.get("/history", headers=HTML)
        assert f"/jobs/{job_id}/files/thumb-source" not in history.text
        # the cover falls back to the first finished result
        assert f"/jobs/{job_id}/files/thumb-1" in history.text


async def test_reuse_restores_the_t2i_mode(make_ui: Any) -> None:
    async for c in make_ui():
        job_id = await make_t2i_job(c)
        html = (await c.get(f"/?reuse={job_id}", headers=HTML)).text
        assert 'name="mode" value="t2i" checked' in html
        assert '<option value="1:1" selected' in html


async def test_user_text_is_escaped(make_ui: Any) -> None:
    async for c in make_ui():
        job_id = await make_job(c, prompt='<script>alert(1)</script> "quoted"')
        html = (await c.get(f"/jobs/{job_id}", headers=HTML)).text
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in html
        history = (await c.get("/history", headers=HTML)).text
        assert "<script>alert(1)</script>" not in history


async def test_history_lists_jobs_with_pagination_and_disk_usage(make_ui: Any) -> None:
    async for c in make_ui():
        empty = await c.get("/history", headers=HTML)
        assert "Nothing here yet" in empty.text
        a = await make_job(c, prompt="alpha job")
        b = await make_job(c, prompt="beta job")
        html = (await c.get("/history", headers=HTML)).text
        assert html.index("beta job") < html.index("alpha job")  # newest first
        assert f'data-job="{a}"' in html and f'data-job="{b}"' in html
        assert "Using" in html and "free on this volume" in html
        assert "Page 1 of 1" in html


async def test_reuse_prefills_the_form(make_ui: Any) -> None:
    async for c in make_ui():
        job_id = await make_job(c, prompt="make it snow", attempts=2)
        html = (await c.get(f"/?reuse={job_id}", headers=HTML)).text
        assert "make it snow" in html
        assert 'value="2"' in html  # attempts
        assert 'value="7"' in html  # seed
        unknown = await c.get("/?reuse=does-not-exist", headers=HTML)
        assert unknown.status_code == 200  # falls back to an empty form


async def test_use_result_as_new_source_creates_a_child_job(make_ui: Any) -> None:
    async for c in make_ui():
        parent = await make_job(c)
        r = await c.post(f"/jobs/{parent}/use-as-source/1")
        assert r.status_code == 303
        page = await c.get(r.headers["location"], headers=HTML)
        assert f'name="source_ref" value="{parent}:1"' in page.text
        assert 'type="file"' not in page.text
        child = await c.post(
            "/jobs",
            data={"prompt": "now blue", "source_ref": f"{parent}:1", "attempts": "1"},
        )
        assert child.status_code == 303
        child_id = child.headers["location"].rsplit("/", 1)[-1]
        meta = (await c.get(f"/jobs/{child_id}/settings")).json()
        assert meta["prompt"] == "now blue"
        assert (await c.post(f"/jobs/{parent}/use-as-source/5")).status_code == 404
        bad = await c.post("/jobs", data={"prompt": "x", "source_ref": f"{parent}:zz"})
        assert bad.status_code == 400


async def test_submit_without_image_is_a_clear_400(make_ui: Any) -> None:
    async for c in make_ui():
        r = await c.post("/jobs", data={"prompt": "x"}, headers={"accept": "application/json"})
        assert r.status_code == 400
        assert "image" in r.json()["message"].lower()


async def test_clear_history_needs_confirmation_and_only_removes_old_jobs(make_ui: Any) -> None:
    async for c in make_ui():
        job_id = await make_job(c)
        r = await c.post(
            "/history/clear", data={"days": "1"}, headers={"accept": "application/json"}
        )
        assert r.status_code == 400
        ok = await c.post("/history/clear", data={"days": "1", "confirm": "yes"})
        assert ok.status_code == 303
        assert ok.headers["location"] == "/history?cleared=0"  # the job is new
        assert (await c.get(f"/jobs/{job_id}/state")).status_code == 200


async def test_html_error_pages_for_browsers_json_for_clients(make_ui: Any) -> None:
    async for c in make_ui():
        page = await c.get("/jobs/00000000-0000-7000-8000-000000000000", headers=HTML)
        assert page.status_code == 404
        assert "<html" in page.text and "does not exist" in page.text
        api = await c.get(
            "/jobs/00000000-0000-7000-8000-000000000000/state",
            headers={"accept": "application/json"},
        )
        assert api.status_code == 404
        assert api.json()["error"]
        missing = await c.get("/nope", headers=HTML)
        assert missing.status_code == 404 and "<html" in missing.text


async def test_no_auth_banner_only_when_exposed(make_ui: Any) -> None:
    async for c in make_ui(app_host="0.0.0.0", app_publish_host="0.0.0.0"):  # noqa: S104
        assert "No authentication is set" in (await c.get("/", headers=HTML)).text
    async for c in make_ui():
        assert "No authentication is set" not in (await c.get("/", headers=HTML)).text


def test_every_language_has_the_same_keys_and_templates_only_use_known_keys() -> None:
    reference = set(STRINGS["en"])
    for lang, table in STRINGS.items():
        assert set(table) == reference, lang
    used: set[str] = set()
    root = Path(__file__).resolve().parents[2] / "src/image_gen/web"
    for path in [*(root / "templates").glob("*.html"), *(root / "static/js").glob("*.js")]:
        used |= set(re.findall(r"""\bt\(\s*['"]([\w.]+)['"]""", path.read_text()))
    used = {k for k in used if not k.endswith(".")}  # dynamic prefixes: see next test
    assert used <= reference, sorted(used - reference)
    assert translate("en", "form.attempts") == "Variants"


def test_dynamic_status_keys_exist() -> None:
    for status in ("queued", "running", "done", "partial", "failed", "cancelled", "interrupted"):
        assert f"job.status.{status}" in STRINGS["en"]


def test_no_external_resources_in_templates_or_css() -> None:
    root = Path(__file__).resolve().parents[2] / "src/image_gen/web"
    for path in [*root.rglob("*.html"), *root.rglob("*.css"), *root.rglob("*.js")]:
        text = path.read_text()
        assert not re.search(r"""(src|href)=["']https?://""", text), path
        assert "@import url(http" not in text, path
        assert "fonts.googleapis" not in text, path


@pytest.mark.parametrize("path", ["/", "/history", "/healthz", "/readyz"])
async def test_head_is_allowed_on_pages_and_probes(make_ui: Any, path: str) -> None:
    async for c in make_ui():
        get = await c.get(path, headers=HTML)
        head = await c.head(path, headers=HTML)
        assert head.status_code == get.status_code == 200, path
        assert head.headers["content-type"] == get.headers["content-type"]


async def test_head_on_a_job_page_and_methods_that_stay_forbidden(make_ui: Any) -> None:
    async for c in make_ui():
        job_id = await make_job(c)
        assert (await c.head(f"/jobs/{job_id}", headers=HTML)).status_code == 200
        assert (await c.head("/jobs/not-a-job", headers=HTML)).status_code == 404
        assert (await c.put("/", headers=HTML)).status_code == 405  # only GET and HEAD


async def test_head_login_page_when_a_token_is_set(make_ui: Any) -> None:
    async for c in make_ui(auth_token="a-long-enough-test-token-123"):
        get = await c.get("/login", headers=HTML)
        head = await c.head("/login", headers=HTML)
        assert head.status_code == get.status_code == 200
