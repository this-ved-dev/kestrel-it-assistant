"""The safety net: give every submitted request a decision run (ADR 0018).

Finds undecided equipment requests older than the threshold (``config/app.yaml``,
``queue.safety_net_after_s``) and enqueues a run for any that have none. Runs that failed
for good, or finished without deciding, are listed for a person to look at: they are
never re-run automatically.

Exit status: 0 when nothing needs a person, 1 when some run failed or stalled.

    uv run python scripts/safety_net.py
    uv run python scripts/safety_net.py --older-than 0     # include brand-new requests
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path

from kestrel.config import Settings
from kestrel.factory import build_operations
from kestrel.worker.safety_net import sweep

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """Sweep once and print what was found."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--older-than", type=float, help="seconds (default: config/app.yaml)")
    args = parser.parse_args(argv)
    settings = Settings.from_env(os.environ if environ is None else environ, ROOT)
    with build_operations(settings) as ops:
        older = (
            timedelta(seconds=args.older_than)
            if args.older_than is not None
            else ops.app.queue.safety_net_after
        )
        report = sweep(ops.ticketing, ops.queue, ops.clock, older_than=older)
    print(f"checked {report.checked} undecided request(s) older than {older}")
    for label, numbers in (
        ("enqueued", report.enqueued),
        ("failed", report.failed),
        ("stalled", report.stalled),
    ):
        if numbers:
            print(f"{label} {len(numbers)}: {', '.join(numbers)}")
    return 1 if report.failed or report.stalled else 0


if __name__ == "__main__":
    sys.exit(main())
