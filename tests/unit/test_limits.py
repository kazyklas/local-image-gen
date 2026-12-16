from __future__ import annotations

from starlette.types import Message, Receive, Scope, Send

from image_gen.api.limits import FORM_SLACK_BYTES, BodyLimitMiddleware


async def drive(
    mw: BodyLimitMiddleware,
    *,
    path: str,
    method: str = "POST",
    headers: list[tuple[bytes, bytes]],
    chunks: list[bytes],
) -> tuple[int, int]:
    """Returns (status, bytes the downstream app managed to read)."""
    scope: Scope = {"type": "http", "method": method, "path": path, "headers": headers}
    queue = [
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ]
    sent: list[Message] = []

    async def receive() -> Message:
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)

    await mw(scope, receive, send)
    return next(m["status"] for m in sent if m["type"] == "http.response.start"), len(sent)


class ReadAll:
    def __init__(self) -> None:
        self.read = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        more = True
        while more:
            msg = await receive()
            self.read += len(msg.get("body", b""))
            more = msg.get("more_body", False)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


async def test_declared_content_length_over_limit_is_rejected_without_reading() -> None:
    app = ReadAll()
    mw = BodyLimitMiddleware(app, max_upload_bytes=1000)
    status, _ = await drive(
        mw,
        path="/jobs",
        headers=[(b"content-length", str(1000 + FORM_SLACK_BYTES + 1).encode())],
        chunks=[b"x"],
    )
    assert status == 413
    assert app.read == 0


async def test_streamed_body_over_limit_is_cut_off() -> None:
    app = ReadAll()
    mw = BodyLimitMiddleware(app, max_upload_bytes=1000)
    chunk = b"x" * 40000
    status, _ = await drive(mw, path="/jobs", headers=[], chunks=[chunk, chunk, chunk])
    assert status == 413
    assert app.read < 3 * 40000


async def test_body_within_limit_passes() -> None:
    mw = BodyLimitMiddleware(ReadAll(), max_upload_bytes=1000)
    status, _ = await drive(mw, path="/jobs", headers=[], chunks=[b"x" * 500])
    assert status == 200


async def test_other_posts_have_a_small_limit() -> None:
    mw = BodyLimitMiddleware(ReadAll(), max_upload_bytes=10**9)
    status, _ = await drive(
        mw, path="/jobs/abc/cancel", headers=[], chunks=[b"x" * (FORM_SLACK_BYTES + 1)]
    )
    assert status == 413


async def test_get_is_never_limited() -> None:
    mw = BodyLimitMiddleware(ReadAll(), max_upload_bytes=1)
    status, _ = await drive(mw, path="/jobs", method="GET", headers=[], chunks=[b"x" * 10**6])
    assert status == 200
