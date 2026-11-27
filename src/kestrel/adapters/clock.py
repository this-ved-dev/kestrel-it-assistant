"""Clock adapters: the system clock, and a fixed clock for tests and the seeded demo."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, tzinfo


class SystemClock:
    """The real time in ``tz`` (UTC by default)."""

    def __init__(self, tz: tzinfo = UTC) -> None:
        self._tz = tz

    def now(self) -> datetime:
        """The current time in the clock's timezone."""
        return datetime.now(self._tz)

    def today(self) -> date:
        """Today's date in the clock's timezone."""
        return self.now().date()


class FixedClock:
    """A clock that only moves when :meth:`advance` is called."""

    def __init__(self, at: datetime) -> None:
        """Start the clock at ``at``.

        Raises:
            ValueError: If ``at`` has no timezone.
        """
        if at.tzinfo is None:
            raise ValueError("FixedClock needs a timezone-aware datetime")
        self._at = at

    def now(self) -> datetime:
        """The fixed time."""
        return self._at

    def today(self) -> date:
        """The fixed time's date."""
        return self._at.date()

    def advance(self, delta: timedelta) -> None:
        """Move the clock forward by ``delta``."""
        self._at += delta
