from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from image_gen.config import Settings


def make(**env: str) -> Settings:
    return Settings(_env_file=None, **env)  # type: ignore[arg-type]  # pydantic-settings init kwargs


def test_defaults_are_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("APP_HOST", "APP_PORT", "AUTH_TOKEN", "BACKEND", "ISOLATION"):
        monkeypatch.delenv(var, raising=False)
    s = make()
    assert s.app_host == "127.0.0.1"
    assert s.app_port == 8765
    assert s.backend == "comfyui"
    assert s.isolation == "none"
    assert s.effective_auth_token() is None
    assert s.is_loopback_bind
    assert s.secrets() == []


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_PORT", "9000")
    monkeypatch.setenv("BACKEND", "mock")
    monkeypatch.setenv("APP_HOST", "0.0.0.0")  # noqa: S104
    s = make()
    assert s.app_port == 9000
    assert s.backend == "mock"
    assert not s.is_loopback_bind


def test_empty_env_values_use_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RETENTION_DAYS", "")
    monkeypatch.setenv("OLLAMA_URL", "")
    s = make()
    assert s.retention_days is None
    assert s.ollama_url is None


def test_token_from_env_is_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_TOKEN", "s3cret-value")
    s = make()
    assert s.effective_auth_token() == "s3cret-value"
    assert "s3cret-value" not in repr(s)
    assert "s3cret-value" not in str(s.model_dump())
    assert s.secrets() == ["s3cret-value"]


def test_token_file_wins_over_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    f = tmp_path / "token"
    f.write_text("from-file\n")
    monkeypatch.setenv("AUTH_TOKEN", "from-env")
    monkeypatch.setenv("AUTH_TOKEN_FILE", str(f))
    assert make().effective_auth_token() == "from-file"


def test_isolation_restart_requires_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISOLATION", "restart")
    monkeypatch.delenv("CONTAINER_SOCKET", raising=False)
    with pytest.raises(ValidationError):
        make()
    monkeypatch.setenv("CONTAINER_SOCKET", "/run/podman/podman.sock")
    assert make().isolation == "restart"


def test_invalid_backend_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BACKEND", "dalle")
    with pytest.raises(ValidationError):
        make()


def test_version_matches_pyproject() -> None:
    import tomllib

    from image_gen import __version__

    root = Path(__file__).resolve().parents[2]
    data = tomllib.loads((root / "pyproject.toml").read_text())
    assert data["project"]["version"] == __version__
