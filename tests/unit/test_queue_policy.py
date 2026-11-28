"""Work-queue rules that need no storage: retry backoff and job keys."""

from __future__ import annotations

from datetime import timedelta

import pytest

from kestrel.domain.queue import DECIDE, RetryPolicy, decide_key


def test_backoff_doubles_and_is_capped() -> None:
    policy = RetryPolicy(max_attempts=6, base_delay_s=2.0, max_delay_s=10.0)

    assert [policy.delay(n) for n in range(1, 6)] == [
        timedelta(seconds=s) for s in (2, 4, 8, 10, 10)
    ]


@pytest.mark.parametrize(
    "bad", [{"max_attempts": 0}, {"base_delay_s": -1.0}, {"base_delay_s": 5.0, "max_delay_s": 1.0}]
)
def test_a_bad_policy_is_refused(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**{"max_attempts": 3, "base_delay_s": 1.0, "max_delay_s": 60.0, **bad})  # type: ignore[arg-type]


def test_one_decision_run_per_request() -> None:
    assert decide_key("REQ-000123") == "decide:REQ-000123" and DECIDE == "decide"
