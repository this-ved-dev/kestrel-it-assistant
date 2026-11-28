"""``python -m kestrel.worker``: the decision worker as its own process.

On SIGTERM (``make down``) it stops leasing, lets the job it is running finish, flushes
spans and exits 0. Its MCP server must be on 127.0.0.1: it signs agent tokens for it.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from kestrel.adapters.clock import FixedClock
from kestrel.adapters.memory.queue import InMemoryWorkQueue
from kestrel.domain.queue import DECIDE, Job, JobState, LeaseLostError, RetryPolicy
from kestrel.worker.__main__ import serve
from kestrel.worker.worker import Worker
from tests.live_mcp import ENVIRON, OFFLINE

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)


def queue() -> InMemoryWorkQueue:
    retry = RetryPolicy(max_attempts=3, base_delay_s=1.0, max_delay_s=1.0)
    return InMemoryWorkQueue(FixedClock(START), retry)


def worker(q: InMemoryWorkQueue, handler: object) -> Worker:
    return Worker(
        queue=q,
        handlers={DECIDE: handler},  # type: ignore[dict-item]
        owner="test-worker",
        lease_for=timedelta(seconds=60),
        concurrency=1,
    )


# --- in process ------------------------------------------------------------------------


def test_a_stop_lets_the_running_job_finish_then_returns() -> None:
    q = queue()
    job = q.enqueue(DECIDE, "decide:REQ0001", {"request_number": "REQ0001"})
    started, release = threading.Event(), threading.Event()

    def handler(_: Job) -> None:
        started.set()
        release.wait(5)

    timer = threading.Timer(0.3, release.set)
    timer.start()
    try:
        code = serve(worker(q, handler), stop_requested=started.is_set, poll_s=0.05)
    finally:
        timer.cancel()

    assert code == 0
    assert release.is_set()  # it waited for the job instead of abandoning it
    ended = q.get(job.job_id)
    assert ended is not None and ended.state is JobState.DONE


def test_a_stop_with_nothing_running_returns_at_once() -> None:
    began = time.monotonic()

    code = serve(worker(queue(), lambda _: None), stop_requested=lambda: True, poll_s=0.05)

    assert code == 0
    assert time.monotonic() - began < 5


def test_a_worker_loop_that_dies_is_reported() -> None:
    q = queue()
    q.enqueue(DECIDE, "decide:REQ0002", {"request_number": "REQ0002"})

    def handler(_: Job) -> None:
        raise LeaseLostError("someone else holds it")

    assert serve(worker(q, handler), stop_requested=lambda: False, poll_s=0.05) == 1


# --- as a process ----------------------------------------------------------------------


def env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "KESTREL_DOTENV": "/nonexistent",
        "KESTREL_DATA_DIR": str(tmp_path),
        **ENVIRON,
        **OFFLINE,
        **extra,
    }


def start(tmp_path: Path, *args: str, **extra: str) -> tuple[subprocess.Popen[bytes], Path]:
    log = tmp_path / "worker.log"
    with log.open("wb") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "kestrel.worker", *args],
            cwd=ROOT,
            env=env(tmp_path, **extra),
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    return process, log


def test_sigterm_stops_the_process_cleanly(tmp_path: Path) -> None:
    process, log = start(tmp_path, KESTREL_RECORDS="sqlite")
    deadline = time.monotonic() + 90
    while "Kestrel worker started" not in log.read_text(encoding="utf-8"):
        assert process.poll() is None, log.read_text(encoding="utf-8")
        assert time.monotonic() < deadline, "the worker did not start"
        time.sleep(0.2)

    process.send_signal(signal.SIGTERM)
    process.wait(timeout=30)
    output = log.read_text(encoding="utf-8")

    assert process.returncode == 0, output
    assert "Phoenix" not in output  # ADR 0037: spans go to the trace store
    assert (tmp_path / "traces.db").exists()
    assert "Kestrel worker stopped" in output


def test_refuses_an_mcp_server_beyond_loopback(tmp_path: Path) -> None:
    process, log = start(tmp_path, "--mcp-url", "http://10.0.0.5:8765/mcp")
    process.wait(timeout=60)
    output = log.read_text(encoding="utf-8")

    assert process.returncode == 2, output
    assert "--mcp-url" in output and "127.0.0.1" in output
