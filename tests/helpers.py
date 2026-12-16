"""Small helpers shared by integration tests."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

import httpx
from PIL import Image

FINISHED = {"done", "partial", "failed", "cancelled", "interrupted"}


def png(size: tuple[int, int] = (96, 64)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (30, 90, 160)).save(out, format="PNG")
    return out.getvalue()


async def prime_csrf(client: httpx.AsyncClient) -> str:
    """Behave like a browser session: get the cookie, send the matching token on every call."""
    token: str = (await client.get("/csrf")).json()["csrf_token"]
    client.headers["X-CSRF-Token"] = token
    return token


@dataclass(frozen=True)
class AuthApp:
    """A running e2e app instance with AUTH_TOKEN set (a login is required)."""

    url: str
    token: str
    data_dir: Path
