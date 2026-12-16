from __future__ import annotations

import io
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from image_gen.errors import InvalidInput, JobNotFound
from image_gen.jobs.models import JobMeta, JobSpec, PresetSnapshot
from image_gen.storage.ids import new_job_id
from image_gen.storage.images import ValidatedImage, validate_upload
from image_gen.storage.store import JobStore


def png(size: tuple[int, int] = (64, 48), color: tuple[int, int, int] = (10, 20, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


def make_spec(prompt: str = "add a hat", attempts: int = 3, seed: int = 100) -> JobSpec:
    return JobSpec(
        prompt=prompt,
        preset=PresetSnapshot(
            name="balanced",
            steps=8,
            cfg=1.0,
            lora=None,
            shift=3.1,
            megapixels=1.0,
            timeout_s=60,
        ),
        base_seed=seed,
        attempts_requested=attempts,
    )


@pytest.fixture
def store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "data", version="9.9.9")


def create(store: JobStore, **kw: object) -> JobMeta:
    src: ValidatedImage = validate_upload(png(), max_bytes=10**6, max_pixels=10**7)
    return store.create(
        spec=make_spec(**kw),  # type: ignore[arg-type]  # test helper kwargs
        source=src,
        working=png((32, 24)),
        working_size=(32, 24),
        backend="mock",
        model="mock",
    )


def test_create_writes_layout_and_meta(store: JobStore) -> None:
    meta = create(store, attempts=3, seed=100)
    d = store.jobs_dir / meta.id
    assert sorted(p.name for p in d.iterdir()) == ["meta.json", "source.png", "thumb-source.webp"]
    assert (d / "source.png").read_bytes() == png()
    on_disk = json.loads((d / "meta.json").read_text())
    assert on_disk["schema_version"] == 1
    assert on_disk["app_version"] == "9.9.9"
    assert on_disk["status"] == "queued"
    assert [a["seed"] for a in on_disk["attempts"]] == [100, 101, 102]
    assert on_disk["preset"]["name"] == "balanced"
    assert on_disk["source"]["width"] == 64
    assert on_disk["source"]["working_width"] == 32


def test_add_result_writes_png_and_thumb(store: JobStore) -> None:
    meta = create(store)
    store.add_result(meta.id, 2, png((300, 200), (200, 0, 0)))
    d = store.jobs_dir / meta.id
    assert (d / "result-2.png").exists()
    with Image.open(d / "thumb-2.webp") as thumb:
        assert thumb.format == "WEBP"
    assert not list(d.glob("*.tmp*"))


def test_add_result_rejects_bad_numbers(store: JobStore) -> None:
    meta = create(store)
    for n in (0, 6, -1):
        with pytest.raises(InvalidInput):
            store.add_result(meta.id, n, png())


def test_save_meta_roundtrip_and_get(store: JobStore) -> None:
    meta = create(store)
    meta.status = "running"
    meta.started_at = datetime.now(UTC)
    store.save_meta(meta)
    got = store.get(meta.id)
    assert got.status == "running"
    assert got.started_at is not None


def test_atomic_write_crash_leaves_old_meta_valid(
    store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    meta = create(store)
    before = (store.jobs_dir / meta.id / "meta.json").read_text()

    def boom(src: str | Path, dst: str | Path) -> None:
        raise OSError("simulated crash between temp write and rename")

    monkeypatch.setattr(os, "replace", boom)
    meta.status = "running"
    with pytest.raises(OSError, match="simulated crash"):
        store.save_meta(meta)
    monkeypatch.undo()

    assert (store.jobs_dir / meta.id / "meta.json").read_text() == before
    assert json.loads(before)["status"] == "queued"  # old file still valid JSON
    assert not list((store.jobs_dir / meta.id).glob("*.tmp*")), "temp file must be cleaned up"


def test_load_all_rebuilds_index_newest_first(tmp_path: Path) -> None:
    s1 = JobStore(tmp_path, version="1")
    ids = [create(s1).id for _ in range(5)]
    s2 = JobStore(tmp_path, version="1")  # a "restart"
    report = s2.load_all()
    assert [m.id for m in report.jobs] == list(reversed(ids))
    assert report.problems == []
    items, total = s2.list(offset=0, limit=2)
    assert total == 5
    assert [m.id for m in items] == list(reversed(ids))[:2]
    items, _ = s2.list(offset=4, limit=10)
    assert [m.id for m in items] == [ids[0]]


@pytest.mark.parametrize("status", ["running", "queued"])
def test_unfinished_jobs_become_interrupted_on_start(tmp_path: Path, status: str) -> None:
    s1 = JobStore(tmp_path, version="1")
    meta = create(s1)
    meta.status = status  # type: ignore[assignment]  # parametrised literal
    meta.attempts[0].status = "done"
    meta.attempts[1].status = "running"
    s1.save_meta(meta)
    s2 = JobStore(tmp_path, version="1")
    s2.load_all()
    got = s2.get(meta.id)
    assert got.status == "interrupted"
    assert [a.status for a in got.attempts] == ["done", "interrupted", "interrupted"]
    assert got.finished_at is not None
    # persisted, not just in memory
    assert json.loads((tmp_path / "jobs" / meta.id / "meta.json").read_text())["status"] == (
        "interrupted"
    )


def test_corrupt_or_missing_meta_is_reported_not_fatal(tmp_path: Path) -> None:
    s1 = JobStore(tmp_path, version="1")
    good = create(s1)
    corrupt = create(s1)
    missing = create(s1)
    (tmp_path / "jobs" / corrupt.id / "meta.json").write_text("{not json")
    (tmp_path / "jobs" / missing.id / "meta.json").unlink()
    (tmp_path / "jobs" / "not-an-id").mkdir()
    (tmp_path / "jobs" / "stray.txt").write_text("x")

    report = JobStore(tmp_path, version="1").load_all()
    assert [m.id for m in report.jobs] == [good.id]
    reported = {p.split(":")[0] for p in report.problems}
    assert reported == {corrupt.id, missing.id}


def test_get_unknown_job_is_not_found(store: JobStore) -> None:
    with pytest.raises(JobNotFound):
        store.get(new_job_id())


def test_delete_removes_files_and_index(store: JobStore) -> None:
    meta = create(store)
    store.delete(meta.id)
    assert not (store.jobs_dir / meta.id).exists()
    assert store.list(offset=0, limit=10) == ([], 0)
    with pytest.raises(JobNotFound):
        store.delete(meta.id)


def test_delete_older_than_only_removes_old_finished_jobs(tmp_path: Path) -> None:
    now = datetime(2026, 11, 15, tzinfo=UTC)
    clock: list[datetime] = [now - timedelta(days=40)]
    store = JobStore(tmp_path, version="1", clock=lambda: clock[0])
    old_done = create(store)
    old_done.status = "done"
    store.save_meta(old_done)
    old_running = create(store)  # old but still active: must survive
    old_running.status = "running"
    store.save_meta(old_running)
    clock[0] = now - timedelta(days=2)
    recent = create(store)
    clock[0] = now
    assert store.delete_older_than(30) == 1
    remaining = {m.id for m in store.list(offset=0, limit=10)[0]}
    assert remaining == {old_running.id, recent.id}


def test_disk_usage_counts_job_files(store: JobStore) -> None:
    empty = store.disk_usage()
    assert empty.jobs_bytes == 0
    assert empty.free_bytes > 0
    meta = create(store)
    store.add_result(meta.id, 1, png((200, 200)))
    usage = store.disk_usage()
    assert usage.jobs_bytes >= len(png()) + len(png((200, 200)))


def test_new_ids_sort_newest_first_even_with_equal_timestamps(store: JobStore) -> None:
    ids = [create(store).id for _ in range(30)]
    listed = [m.id for m in store.list(offset=0, limit=100)[0]]
    assert listed == sorted(ids, reverse=True)


def test_resolve_file_whitelist(store: JobStore) -> None:
    meta = create(store)
    store.add_result(meta.id, 1, png())
    for name in ("source", "thumb-source", "result-1", "thumb-1"):
        path, mime = store.resolve_file(meta.id, name)
        assert path.exists()
        assert mime in {"image/png", "image/webp"}
    for name in ("result-2", "meta.json", "../source.png", "result-1.png", "RESULT-1", "result-6"):
        with pytest.raises((JobNotFound, InvalidInput)):
            store.resolve_file(meta.id, name)


def test_helpers_are_callable() -> None:
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731
    assert clock().tzinfo is not None
