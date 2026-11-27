"""The Clock port: every "today" in the system comes from here, so tests and demos can fix it."""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    """Current time. ``now()`` is always timezone-aware."""

    def now(self) -> datetime:
        """The current timezone-aware time."""
        ...

    def today(self) -> date:
        """The current date in the clock's timezone."""
        ...
