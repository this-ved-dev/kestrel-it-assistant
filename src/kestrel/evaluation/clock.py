"""The evaluation clock guard (ADR 0013).

Asset ages, refresh dates and warranty checks are computed from "today". The seed data and
the golden set describe one date (the dataset's ``as_of``), so an evaluation run on the
system clock would drift as real days pass. Every evaluation run calls
:func:`require_pinned_clock` before doing anything else.
"""

from __future__ import annotations

from datetime import date

from kestrel.config import Settings
from kestrel.errors import ConfigurationError


class UnpinnedClockError(ConfigurationError):
    """KESTREL_AS_OF is unset, or differs from the dataset's as_of date."""


def require_pinned_clock(settings: Settings, dataset_as_of: date) -> date:
    """Return the pinned date, or fail if it isn't the dataset's.

    Raises:
        UnpinnedClockError: If ``KESTREL_AS_OF`` is unset or a different date.
    """
    expected = dataset_as_of.isoformat()
    if settings.as_of is None:
        raise UnpinnedClockError(
            f"KESTREL_AS_OF is unset; evaluation runs must set KESTREL_AS_OF={expected}, "
            "the dataset's as_of date"
        )
    if settings.as_of != dataset_as_of:
        raise UnpinnedClockError(
            f"KESTREL_AS_OF={settings.as_of.isoformat()} differs from the dataset's as_of "
            f"date {expected}; evaluation runs must set KESTREL_AS_OF={expected}"
        )
    return settings.as_of
