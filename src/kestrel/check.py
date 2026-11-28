"""``python -m kestrel.check``: is this machine configured to run Kestrel?

It reads every file and credential the app needs (:func:`kestrel.factory.check_configuration`)
and prints one line. It writes nothing and calls no model, so it is safe to run anywhere:
before ``make up``, in CI and as the container's start-up check. Exit code 0 means
configured, 1 means not, with the reason on stderr.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

from kestrel.config import Settings
from kestrel.errors import ConfigurationError
from kestrel.factory import check_configuration as check

__all__ = ["check", "main"]

ROOT = Path(__file__).resolve().parents[2]


def main(environ: Mapping[str, str] | None = None) -> int:
    """Check the configuration ``.env`` and the environment describe; 0 if it is complete."""
    env = dict(os.environ if environ is None else environ)
    dotenv = Path(env.get("KESTREL_DOTENV") or ROOT / ".env")
    values = {k: v for k, v in dotenv_values(dotenv).items() if v is not None}
    merged = {**values, **env}  # the real environment wins, as load_dotenv does
    try:
        settings = Settings.from_env(merged, ROOT)
        check(settings, merged)
    except ConfigurationError as exc:
        print(f"Kestrel is not configured: {exc}", file=sys.stderr)
        return 1
    mode = "live (Claude on Foundry)" if settings.llm_provider == "foundry" else "offline"
    print(f"Kestrel is configured: {mode}, data in {settings.data_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
