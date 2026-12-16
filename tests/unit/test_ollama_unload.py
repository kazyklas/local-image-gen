from __future__ import annotations

import httpx

from image_gen.backends.ollama_unload import unload_ollama


def transport(
    models: list[str], *, fail_ps: bool = False
) -> tuple[httpx.MockTransport, list[tuple[str, str, bytes]]]:
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.content))
        if fail_ps:
            raise httpx.ConnectError("down", request=request)
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": m} for m in models]})
        return httpx.Response(200, json={"done": True})

    return httpx.MockTransport(handler), seen


async def test_unloads_every_loaded_model_with_keep_alive_zero() -> None:
    t, seen = transport(["llama3:8b", "qwen2.5:7b"])
    async with httpx.AsyncClient(transport=t) as client:
        names = await unload_ollama(client, "http://ollama:11434")
    assert names == ["llama3:8b", "qwen2.5:7b"]
    posts = [s for s in seen if s[0] == "POST"]
    assert len(posts) == 2
    assert b'"keep_alive":0' in posts[0][2].replace(b" ", b"")
    assert b"llama3:8b" in posts[0][2]
    assert b"qwen2.5:7b" in posts[1][2]


async def test_empty_url_makes_no_http_call() -> None:
    t, seen = transport(["x"])
    async with httpx.AsyncClient(transport=t) as client:
        assert await unload_ollama(client, "") == []
        assert await unload_ollama(client, None) == []
    assert seen == []


async def test_nothing_loaded_posts_nothing() -> None:
    t, seen = transport([])
    async with httpx.AsyncClient(transport=t) as client:
        assert await unload_ollama(client, "http://o:1") == []
    assert [s[1] for s in seen] == ["/api/ps"]


async def test_ollama_down_is_only_a_warning(caplog: object) -> None:
    t, _ = transport([], fail_ps=True)
    async with httpx.AsyncClient(transport=t) as client:
        assert await unload_ollama(client, "http://o:1") == []
