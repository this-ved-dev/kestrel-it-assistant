"""Generate the local MCP signing key into ``.env`` if it isn't there (never printed).

Usage::

    uv run python scripts/keys.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from kestrel.keys import KEY_VARIABLE, ensure_signing_key

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    generated = ensure_signing_key(ROOT / ".env", example=ROOT / ".env.example")
    state = "generated into" if generated else "already set in"
    print(f"{KEY_VARIABLE} {state} .env (the value is not shown)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
