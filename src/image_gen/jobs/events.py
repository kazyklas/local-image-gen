"""Job events and the per-job subscriber hub (SSE source)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

TERMINAL_EVENTS = frozenset({"job_done", "job_failed", "job_cancelled"})


@dataclass(frozen=True)
class JobEvent:
    """`type` is one of: snapshot, queued, started, attempt_started, waiting_backend, progress,
    attempt_done, attempt_failed, job_done, job_failed, job_cancelled."""

    type: str
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def terminal(self) -> bool:
        return self.type in TERMINAL_EVENTS


class EventHub:
    """In-memory fan-out. Holds no history: new subscribers get a state snapshot instead."""

    def __init__(self) -> None:
        self._subs: dict[str, list[asyncio.Queue[JobEvent]]] = {}

    def emit(self, job_id: str, event: JobEvent) -> None:
        for queue in self._subs.get(job_id, []):
            queue.put_nowait(event)

    def register(self, job_id: str) -> asyncio.Queue[JobEvent]:
        queue: asyncio.Queue[JobEvent] = asyncio.Queue()
        self._subs.setdefault(job_id, []).append(queue)
        return queue

    def unregister(self, job_id: str, queue: asyncio.Queue[JobEvent]) -> None:
        subs = self._subs.get(job_id, [])
        if queue in subs:
            subs.remove(queue)
        if not subs:
            self._subs.pop(job_id, None)

    async def stream(
        self, job_id: str, queue: asyncio.Queue[JobEvent], first: JobEvent, finished: bool
    ) -> AsyncIterator[JobEvent]:
        """`first` is the state snapshot; then live events until a terminal one."""
        try:
            yield first
            if finished:
                return
            while True:
                event = await queue.get()
                yield event
                if event.terminal:
                    return
        finally:
            self.unregister(job_id, queue)
