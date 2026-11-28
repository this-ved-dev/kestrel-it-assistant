"""Layer 2 of the authorisation layers (brief section 4.6): the UI is a client with a token.

A client token is a locally signed HS256 JWT like the MCP tokens (ADR 0016), with its own
audience (``kestrel-api``), so neither kind of token works at the other server. Its
subject is the client. Only ``kestrel-ui`` may call the API, and only a call carrying its
token may assert who the employee is (when a conversation or reviewer session starts).
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from kestrel.mcp_server.auth import ALGORITHM, ISSUER

CLIENT_AUDIENCE = "kestrel-api"
UI_CLIENT = "kestrel-ui"
CLIENTS = frozenset({UI_CLIENT})
CLIENT_TTL = timedelta(minutes=15)
_REQUIRED = ["exp", "iat", "iss", "aud", "sub"]


def issue_client_token(
    key: bytes, *, client_id: str, now: datetime | None = None, ttl: timedelta = CLIENT_TTL
) -> str:
    """Sign a client token. ``now`` can be moved only to make negative-test tokens.

    Raises:
        ValueError: For a blank client ID.
    """
    if not client_id.strip():
        raise ValueError("a client token needs a client ID")
    issued = now or datetime.now(UTC)
    payload: dict[str, Any] = {
        "iss": ISSUER,
        "aud": CLIENT_AUDIENCE,
        "sub": client_id,
        "iat": int(issued.timestamp()),
        "exp": int((issued + ttl).timestamp()),
        "jti": secrets.token_urlsafe(12),
    }
    return jwt.encode(payload, key, algorithm=ALGORITHM)


def verify_client_token(key: bytes, token: str) -> str | None:
    """The client ID, if the token is valid and the client is allowed; otherwise None."""
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            audience=CLIENT_AUDIENCE,
            issuer=ISSUER,
            options={"require": _REQUIRED},
        )
    except jwt.PyJWTError:
        return None
    subject = claims.get("sub")
    return subject if isinstance(subject, str) and subject in CLIENTS else None
