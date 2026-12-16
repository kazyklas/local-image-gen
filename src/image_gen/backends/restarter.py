"""Restart the ComfyUI container through the container engine API (opt-in `ISOLATION=restart`).

Talks to the Podman socket over HTTP (`POST /containers/{name}/restart`, Podman's compatible
REST API). Slow by design: it reloads everything. The socket is
root-equivalent, so it is mounted only by the opt-in `compose.isolation.yaml`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

import httpx

from image_gen.errors import BackendError, BackendUnavailable

log = logging.getLogger("image_gen.restarter")


class ComfyRestarter:
    def __init__(
        self,
        client: httpx.AsyncClient,
        container_name: str,
        wait_ready: Callable[[], Awaitable[bool]],
        *,
        ready_timeout_s: float = 300.0,
        poll_s: float = 2.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._name = container_name
        self._wait_ready = wait_ready
        self._timeout = ready_timeout_s
        self._poll = poll_s
        self._sleep = sleep
        self._clock = clock

    @classmethod
    def from_socket(
        cls, socket_path: str, container_name: str, wait_ready: Callable[[], Awaitable[bool]]
    ) -> ComfyRestarter:
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        client = httpx.AsyncClient(transport=transport, base_url="http://engine", timeout=120.0)
        return cls(client, container_name, wait_ready)

    async def restart(self) -> None:
        try:
            r = await self._client.post(f"/containers/{self._name}/restart", params={"t": 10})
        except httpx.TransportError as exc:
            raise BackendUnavailable(detail=f"container engine unreachable: {exc}") from exc
        if r.status_code not in (200, 204):
            raise BackendError(
                "Restarting the ComfyUI container failed.",
                detail=f"engine answered {r.status_code}: {r.text[:300]}",
            )
        deadline = self._clock() + self._timeout
        while self._clock() < deadline:
            if await self._wait_ready():
                return
            await self._sleep(self._poll)
        raise BackendUnavailable("ComfyUI did not come back after the restart.")

    async def aclose(self) -> None:
        await self._client.aclose()
