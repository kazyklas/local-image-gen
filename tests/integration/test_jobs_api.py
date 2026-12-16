from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from helpers import FINISHED, png, prime_csrf
from image_gen.api.app import create_app
from image_gen.backends.mock import MockBackend, MockBehaviour
from image_gen.config import Settings


def parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            if ":" in line and not line.startswith(":"):
                key, _, value = line.partition(":")
                fields[key] = value.lstrip(" ")
        if "event" in fields:
            events.append(
                {
                    "event": fields["event"],
                    "id": fields.get("id"),
                    "data": json.loads(fields["data"]),
                }
            )
    return events


@pytest.fixture
def make_api(tmp_path: Path) -> Callable[..., AsyncIterator[tuple[httpx.AsyncClient, MockBackend]]]:
    async def factory(
        behaviour: MockBehaviour | None = None, **overrides: Any
    ) -> AsyncIterator[tuple[httpx.AsyncClient, MockBackend]]:
        values: dict[str, Any] = {
            "data_dir": tmp_path / "data",
            "backend": "mock",
            "log_format": "text",
        }
        values.update(overrides)
        backend = MockBackend(behaviour)
        app = create_app(Settings(_env_file=None, **values), backend=backend)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                await prime_csrf(client)
                yield client, backend

    return factory


async def submit(
    client: httpx.AsyncClient, *, prompt: str = "add a hat", attempts: int = 3, **extra: str
) -> httpx.Response:
    data = {
        "prompt": prompt,
        "attempts": str(attempts),
        "speed": "balanced",
        "seed": "100",
        **extra,
    }
    return await client.post(
        "/jobs", data=data, files={"image": ("photo.jpg", png(), "image/jpeg")}
    )


async def wait_done(client: httpx.AsyncClient, job_id: str) -> dict[str, Any]:
    async with asyncio.timeout(10):
        while True:
            state = (await client.get(f"/jobs/{job_id}/state")).json()
            if state["status"] in FINISHED and state["position"] is None:
                return state  # type: ignore[no-any-return]  # JSON
            await asyncio.sleep(0.01)


async def test_submit_redirects_and_job_completes(make_api: Any) -> None:
    async for client, _ in make_api():
        r = await submit(client)
        assert r.status_code == 303
        location = r.headers["location"]
        assert location.startswith("/jobs/")
        job_id = location.rsplit("/", 1)[-1]
        state = await wait_done(client, job_id)
        assert state["status"] == "done"
        assert [a["seed"] for a in state["attempts"]] == [100, 101, 102]
        settings = (await client.get(f"/jobs/{job_id}/settings")).json()
        assert settings == {
            "prompt": "add a hat", "negative": None, "speed": "balanced",
            "attempts": 3, "seed": 100, "megapixels": 1.0,
            "mode": "edit", "width": 0, "height": 0,
        }  # fmt: skip
        listing = (await client.get("/jobs")).json()
        assert listing["total"] == 1
        assert listing["items"][0]["id"] == job_id


async def submit_t2i(client: httpx.AsyncClient, **extra: str) -> httpx.Response:
    data = {
        "prompt": "a lighthouse in a storm",
        "attempts": "1",
        "speed": "balanced",
        "seed": "5",
        "mode": "t2i",
        "aspect": "16:9",
        **extra,
    }
    return await client.post("/jobs", data=data)  # no image at all


async def test_t2i_submit_completes_without_an_image(make_api: Any) -> None:
    async for client, backend in make_api():
        r = await submit_t2i(client)
        assert r.status_code == 303
        job_id = r.headers["location"].rsplit("/", 1)[-1]
        state = await wait_done(client, job_id)
        assert state["status"] == "done"
        assert state["mode"] == "t2i"
        assert state["has_source"] is False
        settings = (await client.get(f"/jobs/{job_id}/settings")).json()
        assert settings["mode"] == "t2i"
        assert (settings["width"], settings["height"]) == (1664, 928)
        # the backend ran the generate path, never the edit/upload path
        assert "generate" in backend.kinds()
        assert "edit" not in backend.kinds()
        # there is no source file to serve
        for name in ("source", "thumb-source"):
            assert (await client.get(f"/jobs/{job_id}/files/{name}")).status_code == 404
        # the result is served like any other
        assert (await client.get(f"/jobs/{job_id}/files/result-1")).status_code == 200


async def test_t2i_rejects_unknown_aspect(make_api: Any) -> None:
    async for client, _ in make_api():
        r = await submit_t2i(client, aspect="21:9")
        assert r.status_code == 400
        assert "aspect" in r.json()["message"].lower()


async def test_edit_still_requires_an_image(make_api: Any) -> None:
    async for client, _ in make_api():
        r = await client.post("/jobs", data={"prompt": "hello", "speed": "balanced"})
        assert r.status_code == 400


async def test_files_are_served_with_whitelisted_names_only(make_api: Any) -> None:
    async for client, _ in make_api():
        job_id = (await submit(client, attempts=1)).headers["location"].rsplit("/", 1)[-1]
        await wait_done(client, job_id)
        for name, mime in [
            ("source", "image/png"), ("result-1", "image/png"),
            ("thumb-source", "image/webp"), ("thumb-1", "image/webp"),
        ]:  # fmt: skip
            r = await client.get(f"/jobs/{job_id}/files/{name}")
            assert r.status_code == 200
            assert r.headers["content-type"] == mime
            assert r.headers["x-content-type-options"] == "nosniff"
            assert r.headers["content-disposition"].startswith("inline")
        dl = await client.get(f"/jobs/{job_id}/files/result-1?download=1")
        assert dl.headers["content-disposition"].startswith("attachment")
        assert Image.open(io.BytesIO(dl.content)).format == "PNG"
        for bad in ("meta.json", "result-2", "..%2Fmeta.json", "result-1.png", "source.png"):
            assert (await client.get(f"/jobs/{job_id}/files/{bad}")).status_code == 404


@pytest.mark.parametrize(
    "bad_id", ["nope", "../../etc/passwd", "0192f0a4-7c3e-7d2b-8a11-3f6c1e2d4b5a"]
)
async def test_unknown_or_malformed_ids_are_404(make_api: Any, bad_id: str) -> None:
    async for client, _ in make_api():
        for path in ("state", "settings", "events", "files/source"):
            assert (await client.get(f"/jobs/{bad_id}/{path}")).status_code == 404
        for action in ("cancel", "retry", "delete"):
            assert (await client.post(f"/jobs/{bad_id}/{action}")).status_code == 404


async def test_upload_validation_errors(make_api: Any) -> None:
    async for client, _ in make_api(max_upload_mb=1):
        text = await client.post(
            "/jobs", data={"prompt": "x"}, files={"image": ("a.png", b"just text", "image/png")}
        )
        assert text.status_code == 415
        assert text.json()["error"] == "invalid_input"

        big = png((1500, 1500))  # incompressible-ish noise is not needed: pad instead
        padded = big + b"\0" * (2 * 1024 * 1024)
        r = await client.post(
            "/jobs", data={"prompt": "x"}, files={"image": ("a.png", padded, "image/png")}
        )
        assert r.status_code == 413

        empty_prompt = await client.post(
            "/jobs", data={"prompt": "  "}, files={"image": ("a.png", png(), "image/png")}
        )
        assert empty_prompt.status_code == 400
        bad_attempts = await submit(client, attempts=9)
        assert bad_attempts.status_code == 400
        assert (await submit(client, seed="abc")).status_code == 400
        no_prompt = await client.post("/jobs", files={"image": ("a.png", png(), "image/png")})
        assert no_prompt.status_code == 422


async def test_oversize_chunked_body_without_content_length_is_413(make_api: Any) -> None:
    async for client, _ in make_api(max_upload_mb=1):
        boundary = "xBOUNDARYx"
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="prompt"\r\n\r\nhi\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="a.png"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode()

        async def body(head: bytes = head, boundary: str = boundary) -> AsyncIterator[bytes]:
            yield head
            for _ in range(40):  # 40 x 64 KiB = 2.5 MiB, never declared up front
                yield b"\0" * 65536
            yield f"\r\n--{boundary}--\r\n".encode()

        r = await client.post(
            "/jobs",
            content=body(),
            headers={"content-type": f"multipart/form-data; boundary={boundary}"},
        )
        assert r.status_code == 413
        assert "content-length" not in r.request.headers


async def test_sse_stream_has_snapshot_progress_and_terminal_event(make_api: Any) -> None:
    async for client, _ in make_api(MockBehaviour(delay_s=0.01, steps=2)):
        job_id = (await submit(client, attempts=2)).headers["location"].rsplit("/", 1)[-1]
        r = await client.get(f"/jobs/{job_id}/events")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["x-accel-buffering"] == "no"
        events = parse_sse(r.text)
        types = [e["event"] for e in events]
        assert types[0] == "snapshot"
        assert types[-1] == "job_done"
        assert types.count("attempt_done") == 2
        assert [int(e["id"]) for e in events] == list(range(1, len(events) + 1))
        done = [e for e in events if e["event"] == "attempt_done"]
        assert done[0]["data"]["url"].endswith("/files/result-1")


async def test_sse_reconnect_replays_current_state(make_api: Any) -> None:
    async for client, _ in make_api():
        job_id = (await submit(client, attempts=2)).headers["location"].rsplit("/", 1)[-1]
        await wait_done(client, job_id)
        r = await client.get(f"/jobs/{job_id}/events", headers={"Last-Event-ID": "7"})
        events = parse_sse(r.text)
        assert [e["event"] for e in events] == ["snapshot"]
        snap = events[0]["data"]
        assert snap["status"] == "done"
        assert [a["status"] for a in snap["attempts"]] == ["done", "done"]
        assert all(a["url"] for a in snap["attempts"])


async def test_cancel_retry_delete_over_http(make_api: Any) -> None:
    async for client, backend in make_api(MockBehaviour(delay_s=0.03, steps=4, fail_attempts={2})):
        first = (await submit(client, attempts=3)).headers["location"].rsplit("/", 1)[-1]
        second = (
            (await submit(client, attempts=1, prompt="queued"))
            .headers["location"]
            .rsplit("/", 1)[-1]
        )
        assert (await client.post(f"/jobs/{first}/delete")).status_code == 409
        assert (await client.post(f"/jobs/{second}/cancel")).json() == {"cancelled": True}
        state = await wait_done(client, first)
        assert state["status"] == "partial"
        backend.behaviour.fail_attempts.clear()
        assert (await client.post(f"/jobs/{first}/retry")).status_code == 200
        assert (await wait_done(client, first))["status"] == "done"
        assert (
            await client.post(f"/jobs/{first}/retry")
        ).status_code == 409  # nothing left to retry
        assert (await client.post(f"/jobs/{first}/delete")).json() == {"deleted": True}
        assert (await client.get(f"/jobs/{first}/state")).status_code == 404
        assert (await client.post(f"/jobs/{second}/cancel")).json() == {"cancelled": False}


async def test_queue_full_is_429_with_retry_after(make_api: Any) -> None:
    async for client, _ in make_api(MockBehaviour(delay_s=0.05, steps=3), max_queue=1):
        assert (await submit(client, attempts=1)).status_code == 303
        r = await submit(client, attempts=1)
        assert r.status_code == 429
        assert r.headers["retry-after"]


async def test_history_survives_an_app_restart(tmp_path: Path) -> None:
    values: dict[str, Any] = {
        "data_dir": tmp_path / "data",
        "backend": "mock",
        "log_format": "text",
    }
    app1 = create_app(Settings(_env_file=None, **values), backend=MockBackend())
    async with (
        app1.router.lifespan_context(app1),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app1), base_url="http://t") as c,
    ):
        await prime_csrf(c)
        job_id = (await submit(c, attempts=2)).headers["location"].rsplit("/", 1)[-1]
        await wait_done(c, job_id)
    app2 = create_app(Settings(_env_file=None, **values), backend=MockBackend())
    async with (
        app2.router.lifespan_context(app2),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://t") as c,
    ):
        listing = (await c.get("/jobs")).json()
        assert [i["id"] for i in listing["items"]] == [job_id]
        assert (await c.get(f"/jobs/{job_id}/files/result-2")).status_code == 200


async def test_unwritable_storage_gives_503_not_a_crash(tmp_path: Path) -> None:
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x")
    settings = Settings(
        _env_file=None, data_dir=blocker / "data", backend="mock", log_format="text"
    )
    app = create_app(settings, backend=MockBackend())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
    ):
        await prime_csrf(c)
        assert (await c.get("/healthz")).status_code == 200
        ready = await c.get("/readyz")
        assert ready.status_code == 503
        assert "data_not_writable" in ready.json()["reasons"]
        assert (await submit(c)).status_code == 503
