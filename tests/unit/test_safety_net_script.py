"""scripts/safety_net.py: one sweep over the local database, printed."""

from __future__ import annotations

import importlib.util
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from kestrel.config import Settings
from kestrel.domain.queue import decide_key
from kestrel.factory import build_container
from tests.unit.test_factory import new_request

ROOT = Path(__file__).resolve().parents[2]
LOCAL = {
    "KESTREL_LLM_PROVIDER": "fake",
    "KESTREL_RECORDS": "sqlite",
    "KESTREL_VECTOR_STORE": "memory",
    "KESTREL_RETRIEVAL_MODELS": "fake",
}


def load_main():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("safety_net", ROOT / "scripts" / "safety_net.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["safety_net"] = module
    spec.loader.exec_module(module)
    return module.main


def test_a_request_without_a_run_gets_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"KESTREL_DATA_DIR": str(tmp_path), **LOCAL}
    with build_container(Settings.from_env(env, ROOT), environ={}) as c:
        number = c.ticketing.create(new_request()).request_number

    status = load_main()(["--older-than", "0"], environ=env)

    assert status == 0
    out = capsys.readouterr().out
    assert f"enqueued 1: {number}" in out
    with build_container(Settings.from_env(env, ROOT), environ={}) as c:
        assert c.queue.by_key(decide_key(number)) is not None


def test_failed_runs_make_it_exit_non_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"KESTREL_DATA_DIR": str(tmp_path), **LOCAL}
    with build_container(Settings.from_env(env, ROOT), environ={}) as c:
        number = c.ticketing.create(new_request()).request_number
        job = c.queue.enqueue("decide", decide_key(number), {"request_number": number})
        c.queue.lease("w", lease_for=timedelta(seconds=30), limit=1)
        c.queue.fail(job.job_id, "w", "boom", retry=False)

    assert load_main()(["--older-than", "0"], environ=env) == 1
    assert f"failed 1: {number}" in capsys.readouterr().out


def test_memory_records_are_refused(tmp_path: Path) -> None:
    from kestrel.errors import ConfigurationError

    env = {"KESTREL_DATA_DIR": str(tmp_path), **LOCAL, "KESTREL_RECORDS": "memory"}

    with pytest.raises(ConfigurationError, match="KESTREL_RECORDS=sqlite"):
        load_main()([], environ=env)
