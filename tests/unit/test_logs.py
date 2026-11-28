"""Structured JSON logs with request IDs and no employee free text (brief section 8)."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest

from kestrel.logs import FIELDS, JsonFormatter, configure_logging, log_context
from kestrel.mcp_server.__main__ import main as mcp_main


@pytest.fixture
def lines() -> tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("kestrel.test_logs")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger, stream


def read(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_one_json_object_per_line_with_the_request_id(lines) -> None:  # type: ignore[no-untyped-def]
    logger, stream = lines

    with log_context(request_id="run-1"):
        logger.info("decided", extra={"request_number": "REQ-000001", "status": "approved"})
    logger.info("outside")

    first, second = read(stream)
    assert first["message"] == "decided" and first["request_id"] == "run-1"
    assert first["request_number"] == "REQ-000001" and first["status"] == "approved"
    assert first["level"] == "INFO" and first["logger"] == "kestrel.test_logs"
    assert "ts" in first
    assert "request_id" not in second


def test_fields_outside_the_allowlist_are_dropped(lines) -> None:  # type: ignore[no-untyped-def]
    logger, stream = lines

    logger.info("read", extra={"text": "my injured wrist", "reason": "secret", "kind": "request"})

    [entry] = read(stream)
    assert "text" not in entry and "reason" not in entry
    assert entry["kind"] == "request"
    assert "injured" not in stream.getvalue()


def test_an_exception_logs_its_type_only(lines) -> None:  # type: ignore[no-untyped-def]
    logger, stream = lines

    try:
        raise RuntimeError("the employee wrote: my back pain")
    except RuntimeError:
        logger.exception("failed")

    [entry] = read(stream)
    assert entry["error"] == "RuntimeError"
    assert "back pain" not in stream.getvalue() and "Traceback" not in stream.getvalue()


def test_the_allowlist_has_no_free_text_fields() -> None:
    assert not {"text", "question", "reason", "justification", "description"} & FIELDS


def test_configure_logging_installs_one_json_handler() -> None:
    configure_logging("INFO")
    configure_logging("INFO")

    root = logging.getLogger("kestrel")
    assert len(root.handlers) == 1
    assert isinstance(root.handlers[0].formatter, JsonFormatter)


def test_the_mcp_server_logs_as_json_from_the_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = logging.getLogger("kestrel")
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "propagate", True)
    monkeypatch.setenv("KESTREL_DOTENV", str(tmp_path / "none.env"))

    assert mcp_main(["--port", "0"], environ={"KESTREL_DATA_DIR": str(tmp_path)}) == 1
    assert [type(h.formatter) for h in root.handlers] == [JsonFormatter]
