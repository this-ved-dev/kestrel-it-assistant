"""Sync the policy index with ``policy/`` and report what changed (incremental; ADR 0007).

Usage::

    uv run python scripts/reindex.py

Only new or edited sections are re-embedded; retired sections and documents are removed;
superseded versions are quarantined. Reads the same ``KESTREL_*`` settings as the app.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from kestrel.config import Settings
from kestrel.errors import ConfigurationError
from kestrel.factory import build_index

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    """Run one sync and print a one-line report."""
    load_dotenv(os.environ.get("KESTREL_DOTENV") or ROOT / ".env")
    try:
        settings = Settings.from_env(os.environ, ROOT)
        index = build_index(settings)
    except (ConfigurationError, FileNotFoundError, ValueError) as exc:
        print(f"reindex failed: {exc}", file=sys.stderr)
        return 1
    r = index.report
    where = settings.chroma_dir if settings.vector_store == "chroma" else "memory"
    print(f"index: {where} (corpus {index.fingerprint})")
    print(f"chunks: {len(r.chunks)}")
    print(f"added {r.added}, updated {r.updated}, removed {r.removed}, unchanged {r.unchanged}")
    print(f"quarantined: {', '.join(index.quarantined) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
