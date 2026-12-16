from __future__ import annotations

import httpx
import pytest

from fakes.comfy_fake import FakeTime
from image_gen.backends.restarter import ComfyRestarter
from image_gen.errors import BackendError, BackendUnavailable


async def test_restart_calls_the_engine_then_waits_until_comfy_is_back() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(204)

    answers = iter([False, False, True])
    ready_calls = 0

    async def ready() -> bool:
        nonlocal ready_calls
        ready_calls += 1
        return next(answers)

    t = FakeTime()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://e") as c:
        await ComfyRestarter(c, "image-gen-comfyui", ready, sleep=t.sleep, clock=t.clock).restart()
    assert seen == [("POST", "/containers/image-gen-comfyui/restart")]
    assert ready_calls == 3


async def test_engine_error_is_a_backend_error() -> None:
    async def ready() -> bool:
        return True

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="no such container")),
        base_url="http://e",
    ) as c:
        with pytest.raises(BackendError):
            await ComfyRestarter(c, "x", ready).restart()


async def test_unreachable_engine_socket() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no socket", request=request)

    async def ready() -> bool:
        return True

    async with httpx.AsyncClient(transport=httpx.MockTransport(boom), base_url="http://e") as c:
        with pytest.raises(BackendUnavailable):
            await ComfyRestarter(c, "x", ready).restart()


async def test_comfy_never_comes_back() -> None:
    async def never() -> bool:
        return False

    t = FakeTime()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(204)), base_url="http://e"
    ) as c:
        r = ComfyRestarter(c, "x", never, ready_timeout_s=10, sleep=t.sleep, clock=t.clock)
        with pytest.raises(BackendUnavailable):
            await r.restart()
