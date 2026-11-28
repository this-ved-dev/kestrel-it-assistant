"""Generate the local signing key into ``.env`` (brief section 10: the setup step does it).

Only a missing or blank ``KESTREL_MCP_SIGNING_KEY`` is written; every other line is kept as
it is. If ``.env`` doesn't exist it is created from ``.env.example``. The file is left
readable by its owner only. The key is never printed or logged.
"""

from __future__ import annotations

import secrets
import shutil
from pathlib import Path

KEY_VARIABLE = "KESTREL_MCP_SIGNING_KEY"
KEY_BYTES = 48


def ensure_signing_key(env_file: Path, *, example: Path | None = None) -> bool:
    """Make sure ``env_file`` holds a signing key. Return True if one was generated."""
    if not env_file.exists():
        if example is not None and example.exists():
            shutil.copyfile(example, env_file)
        else:
            env_file.touch()
    env_file.chmod(0o600)
    text = env_file.read_text(encoding="utf-8")
    lines = text.splitlines()
    prefix = f"{KEY_VARIABLE}="
    found = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    if found and _value(lines[found[-1]][len(prefix) :]):
        return False
    entry = prefix + secrets.token_urlsafe(KEY_BYTES)
    if found:
        lines[found[-1]] = entry
        env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        separator = "" if not text or text.endswith("\n") else "\n"
        env_file.write_text(f"{text}{separator}{entry}\n", encoding="utf-8")
    return True


def _value(raw: str) -> str:
    """The value without a trailing ``# comment`` or whitespace."""
    return raw.split("#", 1)[0].strip()
