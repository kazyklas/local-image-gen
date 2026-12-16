"""Metrics (D-29), structured logs (D-28) and retention (never auto-delete)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from prometheus_client.parser import text_string_to_metric_families

from helpers import FINISHED, png, prime_csrf
from image_gen.api.app import create_app
from image_gen.api.metrics import OTHER, UNMATCHED, Metrics
from image_gen.backends.mock import MockBackend
from image_gen.config import Settings

PROMPT = "UNIQUE-PROMPT-TEXT-9f3a"


@pytest.fixture
def make_app(tmp_path: Path) -> Callable[..., AsyncIterator[httpx.AsyncClient]]:
    async def factory(**overrides: Any) -> AsyncIterator[httpx.AsyncClient]:
        values: dict[str, Any] = {"data_dir": tmp_path / "data", "backend": "mock"}
        values.update(overrides)
        values.setdefault("log_format", "text")
        app = create_app(Settings(_env_file=None, **values), backend=MockBackend())
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                await prime_csrf(client)
                yield client

    return factory


async def run_job(c: httpx.AsyncClient, prompt: str = PROMPT, attempts: int = 2) -> str:
    r = await c.post(
        "/jobs",
        data={"prompt": prompt, "attempts": str(attempts), "speed": "balanced", "seed": "1"},
        files={"image": ("p.png", png(), "image/png")},
    )
    job_id = r.headers["location"].rsplit("/", 1)[-1]
    for _ in range(300):
        if (await c.get(f"/jobs/{job_id}/state")).json()["status"] in FINISHED:
            return job_id
        await asyncio.sleep(0.02)
    raise AssertionError("job did not finish")


# ------------------------------------------------------------------ metrics
async def test_metrics_endpoint_is_absent_by_default(make_app: Any) -> None:
    async for c in make_app():
        assert (await c.get("/metrics")).status_code == 404


async def test_metrics_after_a_job(make_app: Any) -> None:
    async for c in make_app(metrics_enabled=True):
        job_id = await run_job(c)
        await c.get(f"/jobs/{job_id}")
        await c.get("/definitely/not/a/route/12345")
        body = (await c.get("/metrics")).text
        assert 'image_gen_jobs_total{preset="balanced",status="done"} 1.0' in body
        assert 'image_gen_attempts_total{preset="balanced",status="done"} 2.0' in body
        assert 'image_gen_attempt_duration_seconds_count{preset="balanced"} 2.0' in body
        assert "image_gen_queue_depth 0.0" in body
        assert 'route="/jobs/{job_id}"' in body
        assert f'route="{UNMATCHED}"' in body


async def test_labels_come_only_from_closed_sets_and_leak_nothing(make_app: Any) -> None:
    async for c in make_app(metrics_enabled=True):
        job_id = await run_job(c)
        await c.get(f"/jobs/{job_id}/state")
        await c.get("/whatever?q=" + PROMPT)
        text = (await c.get("/metrics")).text
    assert PROMPT not in text and job_id not in text and "127.0.0.1" not in text
    allowed: dict[str, set[str]] = {
        "preset": {"fast", "balanced", "quality", OTHER},
        "status": {"done", "partial", "failed", "cancelled", "interrupted"},
        "backend": {"comfyui", "mock", OTHER},
        "method": {"GET", "POST", "HEAD", "OPTIONS", "PUT", "PATCH", "DELETE", OTHER},
        "status_class": {"1xx", "2xx", "3xx", "4xx", "5xx", OTHER},
        "le": set(),  # histogram buckets: numeric, checked below
        "quantile": set(),
    }
    templates = {"/csrf", "/jobs", "/jobs/{job_id}/state", "/metrics", UNMATCHED}
    seen_labels = 0
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            for key, value in sample.labels.items():
                seen_labels += 1
                if key == "route":
                    assert value in templates, value  # templates only, never concrete paths
                elif key == "le":
                    float(value)
                else:
                    assert key in allowed, f"unexpected label {key}"
                    assert value in allowed[key], f"{key}={value}"
    assert seen_labels > 5


def test_unknown_values_collapse_to_other_or_unmatched() -> None:
    m = Metrics(presets=["fast"], backend="weird", queue_depth=lambda: 0)
    assert m.preset("fast") == "fast"
    assert m.preset("attacker-controlled-name") == OTHER
    assert m.route("/a") == "/a"
    assert m.route(None) == UNMATCHED
    assert m.route("") == UNMATCHED
    assert m.route("no-slash") == UNMATCHED
    assert m.route("/" + "x" * 200) == UNMATCHED
    assert m.route(None) == UNMATCHED
    assert 'backend="other"' in m.render().decode()


async def test_metrics_requires_the_token_when_auth_is_on(make_app: Any) -> None:
    async for c in make_app(metrics_enabled=True, auth_token="metrics-token-12345"):
        assert (await c.get("/metrics", headers={"accept": "application/json"})).status_code == 401
        ok = await c.get("/metrics", headers={"authorization": "Bearer metrics-token-12345"})
        assert ok.status_code == 200 and "image_gen_info" in ok.text


async def test_each_app_has_its_own_registry(make_app: Any) -> None:
    async for c in make_app(metrics_enabled=True):
        await run_job(c)
    async for c in make_app(metrics_enabled=True):
        text = (await c.get("/metrics")).text
        assert 'image_gen_jobs_total{preset="balanced"' not in text  # fresh process-like state


# --------------------------------------------------------------- JSON logs
async def test_json_logs_are_valid_per_line_and_never_contain_the_prompt(
    make_app: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    async for c in make_app(log_format="json", log_level="INFO"):
        capsys.readouterr()
        job_id = await run_job(c)
        await c.get("/history", headers={"accept": "text/html", "x-request-id": "client-req-12345"})
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    records = [json.loads(ln) for ln in lines]  # every line is valid JSON
    assert records
    access = [r for r in records if r["logger"] == "image_gen.access"]
    assert access and all(r.get("request_id") for r in access)
    assert any(r["request_id"] == "client-req-12345" for r in access)
    job_lines = [r for r in records if r["logger"] == "image_gen.runner"]
    assert {r["msg"] for r in job_lines} >= {"job started", "job finished"}
    assert all(r["job_id"] == job_id for r in job_lines)
    started = next(r for r in job_lines if r["msg"] == "job started")
    assert started["prompt_chars"] == len(PROMPT)
    assert PROMPT not in "\n".join(lines)  # INFO carries lengths, never prompt text


async def test_secrets_are_redacted_from_log_output(
    make_app: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    token = "very-secret-token-value"
    async for c in make_app(log_format="json", auth_token=token):
        capsys.readouterr()
        import logging

        logging.getLogger("image_gen.test").warning("oops the token is %s", token)
        await c.get(
            "/jobs", headers={"authorization": f"Bearer {token}", "accept": "application/json"}
        )
    out = capsys.readouterr().out
    assert token not in out


# ---------------------------------------------------------------- retention
def age(jobs_dir: Path, days: int) -> None:
    """Retention goes by `created_at` in meta.json (not file mtimes): move it into the past."""
    from datetime import UTC, datetime, timedelta

    when = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    for meta in jobs_dir.glob("*/meta.json"):
        data = json.loads(meta.read_text())
        data["created_at"] = when
        meta.write_text(json.dumps(data))


async def test_history_never_shrinks_without_retention_days(make_app: Any, tmp_path: Path) -> None:
    async for c in make_app():
        ids = [await run_job(c, f"job {i}", attempts=1) for i in range(3)]
    age(tmp_path / "data" / "jobs", 4000)  # ten years old
    async for c in make_app():  # restart with no RETENTION_DAYS
        await asyncio.sleep(0.2)
        listing = (await c.get("/jobs")).json()
        assert sorted(i["id"] for i in listing["items"]) == sorted(ids)
        r = await c.post("/history/clear", data={"days": "99999", "confirm": "yes"})
        assert r.status_code == 303 and r.headers["location"] == "/history?cleared=0"


async def test_retention_days_removes_only_old_jobs(make_app: Any, tmp_path: Path) -> None:
    async for c in make_app():
        old = await run_job(c, "old", attempts=1)
    age(tmp_path / "data" / "jobs", 40)
    async for c in make_app(retention_days=30):
        fresh = await run_job(c, "fresh", attempts=1)
        for _ in range(100):
            ids = {i["id"] for i in (await c.get("/jobs")).json()["items"]}
            if old not in ids:
                break
            await asyncio.sleep(0.05)
        assert old not in ids and fresh in ids


async def test_manual_clear_deletes_old_jobs_when_asked(make_app: Any, tmp_path: Path) -> None:
    async for c in make_app():
        old = await run_job(c, "old", attempts=1)
        fresh = await run_job(c, "fresh", attempts=1)
        meta_file = tmp_path / "data" / "jobs" / old / "meta.json"
        data = json.loads(meta_file.read_text())
        data["created_at"] = "2020-01-01T00:00:00+00:00"
        meta_file.write_text(json.dumps(data))
        r = await c.post("/history/clear", data={"days": "30", "confirm": "yes"})
        assert r.headers["location"] == "/history?cleared=1"
        ids = {i["id"] for i in (await c.get("/jobs")).json()["items"]}
        assert ids == {fresh}
