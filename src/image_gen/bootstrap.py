"""Model + custom-node bootstrap, run explicitly by `make models` (never by the app).

* pins `ComfyUI-GGUF` at the commit from `models.json` (fails if HEAD differs afterwards)
* installs ComfyUI's `pre-start.sh` hook (adapted from a NixOS ComfyUI deployment) that
  pip-installs custom-node requirements with torch pinned
* downloads every required model file (optional ones with `--with-optional`): resumable
  (HTTP Range), size + sha256 verified, verified files are never downloaded again
* `HF_TOKEN` is optional and read from the environment only; it is never printed or logged
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

import httpx

from image_gen.models_manifest import GgufNode, Manifest, ModelFile, load_manifest

CHUNK = 1024 * 1024
VERIFIED_FILE = ".image-gen-verified.json"
DISK_MARGIN_BYTES = 2 * 1024**3

PRE_START_SH = """\
# Installed by `make models` (image-gen). Sourced by the ComfyUI image before it starts.
# Installs each custom node's requirements once (re-runs only when the file changes), with
# torch pinned so a node cannot downgrade it.
export PIP_USER=true PIP_ROOT_USER_ACTION=ignore PATH="$PATH:/root/.local/bin"
pin=/tmp/torch-pin.txt
pip freeze 2>/dev/null | grep -iE '^(torch|torchvision|torchaudio)==' > "$pin" || true
for node in /root/ComfyUI/custom_nodes/*/; do
  req=""
  for f in requirements-no-cupy.txt requirements.txt; do
    [ -f "$node$f" ] && { req="$node$f"; break; }
  done
  [ -n "$req" ] || continue
  stamp="$node.image-gen-deps"
  sum=$(sha256sum "$req" | cut -d' ' -f1)
  [ "$(cat "$stamp" 2>/dev/null)" = "$sum" ] && continue
  echo "[image-gen] installing deps for $node"
  if pip install -q -c "$pin" -r "$req"; then echo "$sum" > "$stamp"
  else echo "[image-gen] deps failed for $node"; fi
done
"""

GitRunner = Callable[[Sequence[str], Path | None], str]


class BootstrapError(Exception):
    pass


def run_git(args: Sequence[str], cwd: Path | None) -> str:
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "-c", "safe.directory=*", *args],  # noqa: S607
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise BootstrapError(f"git {' '.join(args)} failed: {result.stderr.strip()[:300]}")
    return result.stdout.strip()


# ------------------------------------------------------------------ custom node
def ensure_gguf_node(dest: Path, node: GgufNode, git: GitRunner = run_git) -> str:
    """Make `custom_nodes/ComfyUI-GGUF` a checkout of exactly `node.commit`."""
    target = dest / "custom_nodes" / "ComfyUI-GGUF"
    if target.exists() and not (target / ".git").is_dir():
        raise BootstrapError(f"{target} exists but is not a git checkout; leaving it alone")
    target.mkdir(parents=True, exist_ok=True)
    if not (target / ".git").is_dir():
        git(["init", "-q"], target)
    try:
        head = git(["rev-parse", "-q", "--verify", "HEAD"], target)
    except BootstrapError:
        head = ""
    if head != node.commit:
        with contextlib.suppress(BootstrapError):  # no remote yet on a fresh checkout
            git(["remote", "remove", "origin"], target)
        git(["remote", "add", "origin", node.repo], target)
        git(["fetch", "-q", "--depth", "1", "origin", node.commit], target)
        git(["checkout", "-q", "--force", "--detach", node.commit], target)
        head = git(["rev-parse", "HEAD"], target)
    if head != node.commit:
        raise BootstrapError(f"ComfyUI-GGUF is at {head}, expected {node.commit}")
    return head


def install_pre_start(dest: Path) -> Path:
    path = dest / "user-scripts" / "pre-start.sh"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PRE_START_SH, encoding="utf-8")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------------- models
def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _load_verified(models_dir: Path) -> dict[str, dict[str, int | str]]:
    path = models_dir / VERIFIED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_verified(models_dir: Path, data: dict[str, dict[str, int | str]]) -> None:
    (models_dir / VERIFIED_FILE).write_text(json.dumps(data, indent=2), encoding="utf-8")


def is_verified(models_dir: Path, f: ModelFile, record: dict[str, dict[str, int | str]]) -> bool:
    """True if the file on disk is the right size and its hash is known to match."""
    path = models_dir / f.dest
    if not path.is_file() or path.stat().st_size != f.size:
        return False
    known = record.get(f.dest)
    stat = path.stat()
    if known and known.get("size") == stat.st_size and known.get("mtime_ns") == stat.st_mtime_ns:
        return known.get("sha256") == f.sha256 or f.sha256 is None
    if f.sha256 is None:
        return True
    if sha256_of(path) != f.sha256:
        return False
    record[f.dest] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": f.sha256}
    return True


def download(
    client: httpx.Client,
    f: ModelFile,
    models_dir: Path,
    token: str | None,
    log: Callable[[str], None] = print,
) -> None:
    """Resumable download into `<dest>.part`, then verify and rename."""
    final = models_dir / f.dest
    part = final.with_name(final.name + ".part")
    final.parent.mkdir(parents=True, exist_ok=True)
    headers: dict[str, str] = {}
    if token and httpx.URL(f.url).host.endswith("huggingface.co"):
        headers["Authorization"] = f"Bearer {token}"  # dropped by httpx on cross-host redirects
    have = part.stat().st_size if part.exists() else 0
    if have > f.size:
        part.unlink()
        have = 0
    if have:
        headers["Range"] = f"bytes={have}-"
    started = time.monotonic()
    last_log = started
    with client.stream("GET", f.url, headers=headers, follow_redirects=True) as response:
        if response.status_code == 416 and have == f.size:
            pass  # the part file is already complete
        elif response.status_code == 206 and have:
            _stream_to(response, part, "ab", have, f, started, log, last_log)
        elif response.status_code == 200:
            _stream_to(response, part, "wb", 0, f, started, log, last_log)  # server ignored Range
        else:
            raise BootstrapError(f"{f.filename}: server answered HTTP {response.status_code}")
    size = part.stat().st_size
    if size != f.size:
        raise BootstrapError(f"{f.filename}: downloaded {size} bytes, expected {f.size}")
    if f.sha256 is not None and sha256_of(part) != f.sha256:
        part.unlink()
        raise BootstrapError(f"{f.filename}: sha256 mismatch (partial file deleted)")
    os.replace(part, final)


def _stream_to(
    response: httpx.Response,
    part: Path,
    mode: Literal["ab", "wb"],
    done: int,
    f: ModelFile,
    started: float,
    log: Callable[[str], None],
    last_log: float,
) -> None:
    with part.open(mode) as out:
        for chunk in response.iter_bytes(CHUNK):
            out.write(chunk)
            done += len(chunk)
            now = time.monotonic()
            if now - last_log >= 10:
                last_log = now
                rate = done / max(now - started, 1e-6) / 1e6
                log(f"  {f.filename}: {done / f.size:6.1%} ({rate:.0f} MB/s)")


def run(
    dest: Path,
    manifest: Manifest,
    *,
    with_optional: bool,
    token: str | None,
    client: httpx.Client | None = None,
    git: GitRunner = run_git,
    log: Callable[[str], None] = print,
) -> int:
    models_dir = dest / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    wanted = [f for f in manifest.files if with_optional or not f.optional]

    head = ensure_gguf_node(dest, manifest.comfyui_gguf, git)
    log(f"ComfyUI-GGUF pinned at {head}")
    log(f"installed {install_pre_start(dest)}")

    record = _load_verified(models_dir)
    todo: list[ModelFile] = []
    for f in wanted:
        if is_verified(models_dir, f, record):
            log(f"have   {f.dest} (verified)")
        else:
            todo.append(f)
    _save_verified(models_dir, record)

    need = sum(f.size for f in todo)
    free = shutil.disk_usage(models_dir).free
    if need and free < need + DISK_MARGIN_BYTES:
        raise BootstrapError(
            f"not enough disk space: need {need / 1e9:.1f} GB (+2 GB margin), "
            f"{free / 1e9:.1f} GB free"
        )
    own_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(60.0, read=120.0))
    try:
        for f in todo:
            log(f"fetch  {f.dest} ({f.size / 1e9:.2f} GB)")
            download(http, f, models_dir, token, log)
            record = _load_verified(models_dir)
            if not is_verified(models_dir, f, record):
                raise BootstrapError(f"{f.filename}: verification failed after download")
            _save_verified(models_dir, record)
            log(f"done   {f.dest}")
    finally:
        if own_client:
            http.close()
    log(f"ok: {len(wanted) - len(todo)} already present, {len(todo)} downloaded")
    return len(todo)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m image_gen.bootstrap", description=__doc__)
    parser.add_argument("--dest", type=Path, required=True, help="ComfyUI data directory")
    parser.add_argument("--with-optional", action="store_true", help="also fetch optional models")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path(os.environ.get("MODELS_MANIFEST_PATH") or "models.json"),
    )
    args = parser.parse_args(argv)
    token = os.environ.get("HF_TOKEN") or None
    try:
        run(args.dest, load_manifest(args.manifest), with_optional=args.with_optional, token=token)
    except (BootstrapError, httpx.HTTPError, OSError) as exc:
        print(f"bootstrap failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
