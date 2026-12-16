from __future__ import annotations

import io
import urllib.error
import urllib.request
from typing import Any

import pytest

import image_gen.healthcheck as healthcheck
from image_gen.errors import (
    AttemptCancelled,
    BackendBusy,
    BackendOOM,
    BackendTimeout,
    BackendUnavailable,
    ImageGenError,
    InvalidInput,
    ModelMissing,
    VramNotReleased,
)


@pytest.mark.parametrize(
    ("cls", "code"),
    [
        (BackendUnavailable, "backend_unavailable"),
        (BackendBusy, "backend_busy"),
        (BackendOOM, "out_of_memory"),
        (BackendTimeout, "attempt_timeout"),
        (VramNotReleased, "vram_not_released"),
        (AttemptCancelled, "cancelled"),
        (InvalidInput, "invalid_input"),
        (ModelMissing, "model_missing"),
    ],
)
def test_error_codes_and_default_messages(cls: type[ImageGenError], code: str) -> None:
    err = cls()
    assert err.code == code
    assert err.user_message
    assert str(err) == err.user_message


def test_custom_message_and_detail() -> None:
    err = BackendOOM("custom", detail="CUDA out of memory")
    assert err.user_message == "custom"
    assert err.detail == "CUDA out of memory"
    assert err.retryable


def test_invalid_input_carries_http_status() -> None:
    assert InvalidInput("too big", status_code=413).status_code == 413
    assert InvalidInput().status_code == 400


class FakeResponse(io.BytesIO):
    def __init__(self, status: int) -> None:
        super().__init__(b"{}")
        self.status = status

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_healthcheck_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_urlopen(url: str, timeout: float) -> FakeResponse:
        seen["url"] = url
        return FakeResponse(200)

    monkeypatch.setenv("APP_PORT", "9999")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert healthcheck.main() == 0
    assert seen["url"] == "http://127.0.0.1:9999/healthz"


def test_healthcheck_bad_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: FakeResponse(500))
    assert healthcheck.main() == 1


def test_healthcheck_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(url: str, timeout: float) -> FakeResponse:
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    assert healthcheck.main() == 1
