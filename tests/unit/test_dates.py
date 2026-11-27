"""Calendar arithmetic used for refresh cycles (property-based)."""

from datetime import date

from hypothesis import given
from hypothesis import strategies as st

from kestrel.domain.dates import add_months, whole_months_between

days = st.dates(min_value=date(2000, 1, 1), max_value=date(2040, 12, 31))
months = st.integers(min_value=0, max_value=240)


def test_month_end_is_clamped() -> None:
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert add_months(date(2024, 2, 29), 12) == date(2025, 2, 28)
    assert add_months(date(2022, 11, 15), 48) == date(2026, 11, 15)


@given(days, months)
def test_adds_exactly_n_calendar_months(day: date, n: int) -> None:
    result = add_months(day, n)

    assert (result.year * 12 + result.month) - (day.year * 12 + day.month) == n
    assert result.day <= day.day
    if day.day <= 28:
        assert result.day == day.day


@given(days, months, months)
def test_is_monotonic(day: date, a: int, b: int) -> None:
    low, high = sorted((a, b))
    assert add_months(day, low) <= add_months(day, high)


@given(days, months)
def test_whole_months_between_inverts_add_months(day: date, n: int) -> None:
    assert whole_months_between(day, add_months(day, n)) >= n
    if day.day <= 28:
        assert whole_months_between(day, add_months(day, n)) == n


def test_whole_months_between_counts_completed_months_only() -> None:
    assert whole_months_between(date(2023, 9, 20), date(2026, 11, 27)) == 38
    assert whole_months_between(date(2023, 9, 20), date(2026, 11, 19)) == 37
    assert whole_months_between(date(2026, 11, 27), date(2026, 11, 1)) == 0
