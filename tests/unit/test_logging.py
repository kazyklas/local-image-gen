from __future__ import annotations

import io
import json
import logging

import pytest

from image_gen.logging import (
    REQUEST_ID_RE,
    JsonFormatter,
    RedactFilter,
    new_request_id,
    request_id_var,
    sanitize_request_id,
)


def make_record(msg: str, *args: object) -> logging.LogRecord:
    return logging.LogRecord("t", logging.INFO, __file__, 1, msg, args, None)


def test_json_formatter_emits_valid_json_with_request_id() -> None:
    token = request_id_var.set("req-12345678")
    try:
        line = JsonFormatter().format(make_record("hello %s", "world"))
    finally:
        request_id_var.reset(token)
    data = json.loads(line)
    assert data["msg"] == "hello world"
    assert data["level"] == "INFO"
    assert data["request_id"] == "req-12345678"
    assert "ts" in data


def test_extra_fields_are_included() -> None:
    rec = make_record("x")
    rec.job_id = "abc"
    data = json.loads(JsonFormatter().format(rec))
    assert data["job_id"] == "abc"


def test_redact_filter_masks_secrets() -> None:
    f = RedactFilter(["hunter2-token"])
    rec = make_record("token is %s", "hunter2-token")
    assert f.filter(rec)
    assert "hunter2-token" not in rec.getMessage()
    assert "***" in rec.getMessage()


def test_redact_filter_ignores_empty_secret() -> None:
    f = RedactFilter([""])
    rec = make_record("plain message")
    f.filter(rec)
    assert rec.getMessage() == "plain message"


@pytest.mark.parametrize("value", ["abcd1234", "A-b-C-1-2-3-4-5", "x" * 64])
def test_valid_request_ids_are_kept(value: str) -> None:
    assert sanitize_request_id(value) == value


@pytest.mark.parametrize(
    "value", [None, "", "short", "has space 12345", "x" * 65, "ev\nil-12345678"]
)
def test_invalid_request_ids_are_replaced(value: str | None) -> None:
    out = sanitize_request_id(value)
    assert out != value
    assert REQUEST_ID_RE.fullmatch(out)


def test_new_request_id_unique() -> None:
    assert new_request_id() != new_request_id()


def test_handler_output_is_one_json_object_per_line() -> None:
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(JsonFormatter())
    log = logging.getLogger("test-json-lines")
    log.handlers = [handler]
    log.propagate = False
    log.setLevel(logging.INFO)
    log.info("one")
    log.info("two\nwith newline")
    lines = buf.getvalue().splitlines()
    assert len(lines) == 2
    assert [json.loads(line)["msg"] for line in lines] == ["one", "two\nwith newline"]
