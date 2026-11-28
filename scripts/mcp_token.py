"""Mint a local token for the MCP server, for testing it by hand.

Usage::

    uv run python scripts/mcp_token.py --role Tools.Read --employee KES-1001 --request REQ-000001
    uv run python scripts/mcp_token.py --role Tools.Read --expired         # negative tests
    uv run python scripts/mcp_token.py --role Tools.Read --audience other  # negative tests

The tools accept only a token bound to one run (``--employee`` and ``--request``), and
only that employee's and request's values (ADR 0002). Add ``--role Decisions.Write`` for
``flag_for_human_review``. Prints only the token. The key comes from
``KESTREL_MCP_SIGNING_KEY`` (in ``.env``; create it with ``scripts/keys.py``). Tokens last
15 minutes unless ``--ttl-minutes`` says otherwise.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

from kestrel.errors import ConfigurationError
from kestrel.factory import build_token_issuer
from kestrel.mcp_server.auth import AUDIENCE, ROLES

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--role", action="append", choices=ROLES, required=True)
    parser.add_argument("--subject", default="kestrel-agent")
    parser.add_argument("--ttl-minutes", type=int, default=15)
    parser.add_argument("--audience", default=AUDIENCE, help="change only for negative tests")
    parser.add_argument("--expired", action="store_true", help="issue it already expired")
    parser.add_argument("--employee", help="the run's employee ID; the tools need it")
    parser.add_argument("--request", help="the run's request number; the tools need it")
    args = parser.parse_args(argv)
    load_dotenv(os.environ.get("KESTREL_DOTENV") or ROOT / ".env")
    try:
        issue = build_token_issuer(os.environ)
    except ConfigurationError as exc:
        print(f"mcp token failed: {exc}", file=sys.stderr)
        return 1
    ttl = timedelta(minutes=args.ttl_minutes)
    now = datetime.now(UTC) - (ttl + timedelta(minutes=1) if args.expired else timedelta(0))
    token = issue(
        subject=args.subject,
        roles=args.role,
        now=now,
        ttl=ttl,
        audience=args.audience,
        employee=args.employee,
        request=args.request,
    )
    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
