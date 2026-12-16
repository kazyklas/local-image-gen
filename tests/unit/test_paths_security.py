from __future__ import annotations

from pathlib import Path

import pytest

from image_gen.errors import InvalidInput, JobNotFound
from image_gen.storage.ids import new_job_id
from image_gen.storage.store import JobStore

TRAVERSAL_IDS = [
    "../../etc/passwd",
    "..",
    ".",
    "/etc/passwd",
    "%2e%2e%2f",
    "..%2f..%2f",
    "....//",
    "a" * 300,
    "",
    "0192f0a4-7c3e-7d2b-8a11-3f6c1e2d4b5a/../..",
    "0192f0a4-7c3e-7d2b-8a11-3f6c1e2d4b5a\x00",
    "0192f0a4-7c3e-7d2b-8a11-3f6c1e2d4b5a\n",
]


@pytest.fixture
def store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "data", version="1")


@pytest.mark.parametrize("bad", TRAVERSAL_IDS)
def test_job_ids_must_match_the_id_regex(store: JobStore, bad: str) -> None:
    for call in (store.get, store.delete, store.job_dir):
        with pytest.raises((InvalidInput, JobNotFound)):
            call(bad)
    with pytest.raises((InvalidInput, JobNotFound)):
        store.resolve_file(bad, "source")


def test_symlinked_job_dir_cannot_escape(store: JobStore, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "meta.json").write_text("{}")
    job_id = new_job_id()
    (store.jobs_dir / job_id).symlink_to(outside, target_is_directory=True)
    with pytest.raises((InvalidInput, JobNotFound)):
        store.get(job_id)
    with pytest.raises((InvalidInput, JobNotFound)):
        store.delete(job_id)
    assert (outside / "meta.json").exists()
