"""Verify the decision ledger's hash chain (plan, Audit).

Exit status: 0 when the chain is intact, 1 when any row was changed, removed or reordered,
2 when there is no database to check.

    uv run python scripts/verify_ledger.py            # the database in .data/
    uv run python scripts/verify_ledger.py --db PATH
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from kestrel.adapters.sqlite.ledger import SqliteDecisionLedger
from kestrel.config import Settings
from kestrel.domain.ledger import verify_chain

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    """Check the chain and print the result."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, help="the SQLite database (default: .data/kestrel.db)")
    args = parser.parse_args(argv)
    path: Path = args.db or Settings.from_env(os.environ, ROOT).database_path
    if not path.exists():
        print(f"no database at {path}", file=sys.stderr)
        return 2
    entries = SqliteDecisionLedger(path).entries()
    problems = verify_chain(entries)
    if problems:
        for p in problems:
            print(f"FAIL seq {p.seq}: {p.kind} ({p.detail})")
        print(f"ledger broken: {len(problems)} problem(s) in {len(entries)} entries")
        return 1
    head = entries[-1].row_hash[:12] if entries else "-"
    print(f"ledger ok: {len(entries)} entries, head {head}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
