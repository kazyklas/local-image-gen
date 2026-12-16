from __future__ import annotations

import re
import uuid

from image_gen.storage.ids import JOB_ID_RE, IdGenerator, is_valid_job_id, new_job_id


def test_format_is_uuid_v7() -> None:
    value = new_job_id()
    assert JOB_ID_RE.fullmatch(value)
    parsed = uuid.UUID(value)
    assert parsed.version == 7
    assert parsed.variant == uuid.RFC_4122
    assert re.fullmatch(r"[0-9a-f-]{36}", value)


def test_ten_thousand_ids_sort_in_creation_order_and_are_unique() -> None:
    ids = [new_job_id() for _ in range(10_000)]
    assert len(set(ids)) == 10_000
    assert ids == sorted(ids)


def test_timestamp_prefix_is_current_time() -> None:
    now_ms = 1_800_000_000_123
    gen = IdGenerator(clock_ms=lambda: now_ms)
    value = gen.new()
    ts = int(value.replace("-", "")[:12], 16)
    assert ts == now_ms


def test_monotonic_when_clock_stalls() -> None:
    gen = IdGenerator(clock_ms=lambda: 1_800_000_000_000)
    ids = [gen.new() for _ in range(5_000)]  # more than the 4096 counter values per ms
    assert ids == sorted(ids)
    assert len(set(ids)) == 5_000


def test_monotonic_when_clock_goes_backwards() -> None:
    times = iter([1_800_000_000_500, 1_800_000_000_100, 1_800_000_000_050])
    gen = IdGenerator(clock_ms=lambda: next(times))
    first, second, third = gen.new(), gen.new(), gen.new()
    assert first < second < third


def test_validation() -> None:
    assert is_valid_job_id(new_job_id())
    for bad in [
        "",
        "../etc/passwd",
        "0192f0a4-7c3e-4d2b-8a11-3f6c1e2d4b5a",  # version 4
        "0192F0A4-7C3E-7D2B-8A11-3F6C1E2D4B5A",  # upper case
        "0192f0a4-7c3e-7d2b-8a11-3f6c1e2d4b5a/",
        "0192f0a4-7c3e-7d2b-8a11-3f6c1e2d4b5",
        "%2e%2e",
    ]:
        assert not is_valid_job_id(bad), bad
