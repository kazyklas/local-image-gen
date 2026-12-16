from __future__ import annotations

import hashlib
import shutil
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from image_gen import bootstrap
from image_gen.bootstrap import BootstrapError, ensure_gguf_node, run
from image_gen.models_manifest import GgufNode, Manifest, ModelFile

COMMIT = "6ea2651e7df66d7585f6ffee804b20e92fb38b8a"
BLOBS = {
    "unet/a.gguf": b"A" * 5000,
    "vae/b.safetensors": b"B" * 3000,
    "loras/opt.safetensors": b"C" * 2000,
}


def make_manifest(*, bad_hash: str | None = None) -> Manifest:
    files = []
    for dest, blob in BLOBS.items():
        sha = hashlib.sha256(blob).hexdigest()
        if bad_hash == dest:
            sha = "0" * 64
        files.append(
            ModelFile.model_validate(
                {
                    "id": dest.split("/")[0],
                    "dest": dest,
                    "url": f"https://huggingface.co/x/{dest.rsplit('/', 1)[-1]}",
                    "size": len(blob),
                    "sha256": sha,
                    "optional": dest.startswith("loras"),
                    "loader": {"node": "N", "input": "i"},
                }
            )
        )
    return Manifest(
        schema_version=1,
        comfyui_gguf=GgufNode(repo="https://github.com/city96/ComfyUI-GGUF.git", commit=COMMIT),
        files=tuple(files),
    )


class Server:
    """Serves BLOBS with Range support; records requests."""

    def __init__(self, *, ignore_range: bool = False, truncate_first: int | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.ignore_range = ignore_range
        self.truncate_first = truncate_first

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        name = request.url.path.rsplit("/", 1)[-1]
        blob = next(b for d, b in BLOBS.items() if d.endswith(name))
        rng = request.headers.get("range")
        if rng and not self.ignore_range:
            start = int(rng.removeprefix("bytes=").removesuffix("-"))
            if start >= len(blob):
                return httpx.Response(416)
            return httpx.Response(206, content=blob[start:])
        if self.truncate_first is not None:
            cut, self.truncate_first = self.truncate_first, None
            return httpx.Response(200, content=blob[:cut])
        return httpx.Response(200, content=blob)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


class FakeGit:
    def __init__(self, head_after: str = COMMIT) -> None:
        self.calls: list[tuple[tuple[str, ...], Path | None]] = []
        self.head = ""
        self.head_after = head_after

    def __call__(self, args: Sequence[str], cwd: Path | None) -> str:
        self.calls.append((tuple(args), cwd))
        if args[:1] == ["init"] and cwd is not None:
            (cwd / ".git").mkdir(exist_ok=True)
        if args[:2] == ["rev-parse", "-q"]:
            if not self.head:
                raise BootstrapError("no HEAD")
            return self.head
        if args[:1] == ["checkout"]:
            self.head = self.head_after
        if args[:2] == ["rev-parse", "HEAD"]:
            return self.head
        if args[:2] == ["remote", "remove"] and not self.head:
            raise BootstrapError("no such remote")
        return ""


def test_first_run_downloads_required_files_and_pins_the_node(tmp_path: Path) -> None:
    server, git = Server(), FakeGit()
    logs: list[str] = []
    n = run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=server.client(),
        git=git,
        log=logs.append,
    )
    assert n == 2
    assert (tmp_path / "models/unet/a.gguf").read_bytes() == BLOBS["unet/a.gguf"]
    assert (tmp_path / "models/vae/b.safetensors").read_bytes() == BLOBS["vae/b.safetensors"]
    assert not (tmp_path / "models/loras/opt.safetensors").exists()  # optional is skipped
    assert not list(tmp_path.rglob("*.part"))
    argvs = [c[0] for c in git.calls]
    assert ("fetch", "-q", "--depth", "1", "origin", COMMIT) in argvs
    assert ("checkout", "-q", "--force", "--detach", COMMIT) in argvs
    assert (tmp_path / "user-scripts/pre-start.sh").read_text().startswith("# Installed by")


def test_second_run_downloads_nothing(tmp_path: Path) -> None:
    first = Server()
    run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=first.client(),
        git=FakeGit(),
        log=lambda m: None,
    )
    second = Server()
    git = FakeGit()
    git.head = COMMIT
    n = run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=second.client(),
        git=git,
        log=lambda m: None,
    )
    assert n == 0
    assert second.requests == []
    assert not any(c[0][:1] == ("fetch",) for c in git.calls)  # already at the pin


def test_with_optional_fetches_the_optional_pack(tmp_path: Path) -> None:
    run(
        tmp_path,
        make_manifest(),
        with_optional=True,
        token=None,
        client=Server().client(),
        git=FakeGit(),
        log=lambda m: None,
    )
    assert (tmp_path / "models/loras/opt.safetensors").exists()


def test_interrupted_download_resumes_with_a_range_request(tmp_path: Path) -> None:
    part = tmp_path / "models/unet/a.gguf.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(BLOBS["unet/a.gguf"][:1234])
    server = Server()
    run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=server.client(),
        git=FakeGit(),
        log=lambda m: None,
    )
    unet_requests = [r for r in server.requests if r.url.path.endswith("a.gguf")]
    assert unet_requests[0].headers["range"] == "bytes=1234-"
    assert (tmp_path / "models/unet/a.gguf").read_bytes() == BLOBS["unet/a.gguf"]


def test_server_ignoring_range_restarts_from_zero(tmp_path: Path) -> None:
    part = tmp_path / "models/unet/a.gguf.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(b"garbage-prefix" * 10)
    run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=Server(ignore_range=True).client(),
        git=FakeGit(),
        log=lambda m: None,
    )
    assert (tmp_path / "models/unet/a.gguf").read_bytes() == BLOBS["unet/a.gguf"]


def test_truncated_download_is_an_error_and_keeps_the_part_for_resume(tmp_path: Path) -> None:
    server = Server(truncate_first=100)
    with pytest.raises(BootstrapError, match="expected"):
        run(
            tmp_path,
            make_manifest(),
            with_optional=False,
            token=None,
            client=server.client(),
            git=FakeGit(),
            log=lambda m: None,
        )
    assert (tmp_path / "models/unet/a.gguf.part").stat().st_size == 100
    assert not (tmp_path / "models/unet/a.gguf").exists()


def test_checksum_mismatch_deletes_the_partial_file(tmp_path: Path) -> None:
    with pytest.raises(BootstrapError, match="sha256 mismatch"):
        run(
            tmp_path,
            make_manifest(bad_hash="unet/a.gguf"),
            with_optional=False,
            token=None,
            client=Server().client(),
            git=FakeGit(),
            log=lambda m: None,
        )
    assert not (tmp_path / "models/unet/a.gguf").exists()
    assert not (tmp_path / "models/unet/a.gguf.part").exists()


def test_wrong_size_file_on_disk_is_redownloaded(tmp_path: Path) -> None:
    bad = tmp_path / "models/unet/a.gguf"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"too short")
    server = Server()
    run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=server.client(),
        git=FakeGit(),
        log=lambda m: None,
    )
    assert bad.read_bytes() == BLOBS["unet/a.gguf"]


def test_corrupted_file_of_the_right_size_is_detected_and_replaced(tmp_path: Path) -> None:
    run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=Server().client(),
        git=FakeGit(),
        log=lambda m: None,
    )
    target = tmp_path / "models/unet/a.gguf"
    target.write_bytes(b"X" * len(BLOBS["unet/a.gguf"]))  # same size, wrong content
    n = run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=Server().client(),
        git=FakeGit(),
        log=lambda m: None,
    )
    assert n == 1
    assert target.read_bytes() == BLOBS["unet/a.gguf"]


def test_hf_token_is_sent_only_to_huggingface_and_never_logged(tmp_path: Path) -> None:
    server = Server()
    logs: list[str] = []
    run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token="hf-secret-token-123",
        client=server.client(),
        git=FakeGit(),
        log=logs.append,
    )
    assert all(r.headers["authorization"] == "Bearer hf-secret-token-123" for r in server.requests)
    assert not any("hf-secret-token-123" in line for line in logs)


def test_no_token_means_no_authorization_header(tmp_path: Path) -> None:
    server = Server()
    run(
        tmp_path,
        make_manifest(),
        with_optional=False,
        token=None,
        client=server.client(),
        git=FakeGit(),
        log=lambda m: None,
    )
    assert all("authorization" not in r.headers for r in server.requests)


def test_http_error_is_reported(tmp_path: Path) -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    with pytest.raises(BootstrapError, match="403"):
        run(
            tmp_path,
            make_manifest(),
            with_optional=False,
            token=None,
            client=client,
            git=FakeGit(),
            log=lambda m: None,
        )


def test_not_enough_disk_space_fails_early(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Usage:
        free = 10

    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage())
    server = Server()
    with pytest.raises(BootstrapError, match="disk space"):
        run(
            tmp_path,
            make_manifest(),
            with_optional=False,
            token=None,
            client=server.client(),
            git=FakeGit(),
            log=lambda m: None,
        )
    assert server.requests == []


def test_node_checkout_at_the_wrong_commit_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(BootstrapError, match="expected"):
        ensure_gguf_node(
            tmp_path, GgufNode(repo="https://x/y.git", commit=COMMIT), FakeGit(head_after="f" * 40)
        )


def test_foreign_non_git_node_directory_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "custom_nodes/ComfyUI-GGUF").mkdir(parents=True)
    with pytest.raises(BootstrapError, match="not a git checkout"):
        ensure_gguf_node(tmp_path, GgufNode(repo="https://x/y.git", commit=COMMIT), FakeGit())


def test_cli_reports_failure_with_exit_code_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = bootstrap.main(["--dest", str(tmp_path), "--manifest", str(tmp_path / "missing.json")])
    assert code == 1
    assert "bootstrap failed" in capsys.readouterr().err
