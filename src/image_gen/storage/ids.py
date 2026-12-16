"""Sortable job ids: UUIDv7 (RFC 9562), because `uuid.uuid7` only exists in Python >= 3.14.

Layout: 48-bit unix ms | version 7 | 12-bit counter | variant 10 | 62 random bits.
The counter makes ids strictly increasing within a process even when the clock stalls
or steps backwards, so lexical order == creation order.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable

JOB_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")

_COUNTER_MAX = 0xFFF


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class IdGenerator:
    def __init__(self, clock_ms: Callable[[], int] = _now_ms) -> None:
        self._clock_ms = clock_ms
        self._lock = threading.Lock()
        self._last_ms = 0
        self._counter = 0

    def new(self) -> str:
        with self._lock:
            now = self._clock_ms()
            if now > self._last_ms:
                self._last_ms = now
                self._counter = secrets.randbits(8)  # start low, leave room to count up
            else:
                self._counter += 1
                if self._counter > _COUNTER_MAX:
                    self._last_ms += 1
                    self._counter = 0
            ms, counter = self._last_ms, self._counter
        rand_b = secrets.randbits(62)
        value = (ms & (2**48 - 1)) << 80
        value |= 0x7 << 76
        value |= counter << 64
        value |= 0b10 << 62
        value |= rand_b
        return str(uuid.UUID(int=value))


_generator = IdGenerator()


def new_job_id() -> str:
    return _generator.new()


def is_valid_job_id(value: str) -> bool:
    return JOB_ID_RE.fullmatch(value) is not None
