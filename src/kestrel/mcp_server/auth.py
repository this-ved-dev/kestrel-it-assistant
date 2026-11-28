"""Local tokens for the MCP server: HS256 JWTs with roles (brief sections 4.4 and 4.6).

Every request must carry ``Authorization: Bearer <token>``, and the token's issuer,
audience, expiry and signature are checked on each one. A token that fails any check
verifies to ``None``, which the MCP SDK answers with 401. The token's ``roles`` become its
scopes; each tool checks the role it needs (``Tools.Read`` or ``Decisions.Write``), so a
token without it gets a structured tool error.

The signing key is a local secret generated into ``.env`` by ``scripts/keys.py``. It is
read from the environment only in :mod:`kestrel.factory`, never stored in settings.
"""

from __future__ import annotations

import base64
import binascii
import secrets
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from mcp.server.auth.provider import AccessToken

from kestrel.errors import ConfigurationError

ISSUER = "kestrel-local"
AUDIENCE = "kestrel-mcp"
ALGORITHM = "HS256"
READ_ROLE = "Tools.Read"
WRITE_ROLE = "Decisions.Write"
REVIEW_ROLE = "Reviews.Write"  # a person on the review queue; the subject is their employee ID
ROLES = (READ_ROLE, WRITE_ROLE, REVIEW_ROLE)
DEFAULT_TTL = timedelta(minutes=15)
KEY_VARIABLE = "KESTREL_MCP_SIGNING_KEY"
AGENT_SUBJECT = "kestrel-agent"
"""The token subject for a tool call the model asked for."""
CODE_SUBJECT = "kestrel-gate"
"""The token subject for a tool call the code makes itself (for example, flagging)."""
MIN_KEY_BYTES = 32
_REQUIRED_CLAIMS = ["exp", "iat", "iss", "aud", "sub"]
_RUN_CLAIMS = ("employee", "request")


def decode_signing_key(value: str) -> bytes:
    """Decode the base64url signing key from ``.env``.

    Raises:
        ConfigurationError: If it isn't base64url or is shorter than 32 bytes. The message
            names the variable, never the value.
    """
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) < MIN_KEY_BYTES:
        raise ConfigurationError(
            f"{KEY_VARIABLE} must be a base64url key of at least {MIN_KEY_BYTES} bytes; "
            "run `uv run python scripts/keys.py` to generate one"
        )
    return raw


def issue_token(
    key: bytes,
    *,
    subject: str,
    roles: Iterable[str],
    now: datetime | None = None,
    ttl: timedelta = DEFAULT_TTL,
    audience: str = AUDIENCE,
    issuer: str = ISSUER,
    employee: str | None = None,
    request: str | None = None,
) -> str:
    """Sign a token for ``subject`` with ``roles``.

    ``employee`` and ``request`` bind a token to one decision run: the four tools accept no
    other value. ``audience`` and ``issuer`` can be changed only to make negative-test tokens.

    Raises:
        ValueError: For a blank subject or an unknown role.
    """
    if not subject.strip():
        raise ValueError("a token needs a subject")
    granted = list(dict.fromkeys(roles))
    unknown = [r for r in granted if r not in ROLES]
    if unknown:
        raise ValueError(f"unknown roles: {', '.join(unknown)}; known: {', '.join(ROLES)}")
    issued = now or datetime.now(UTC)
    payload: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": subject,
        "roles": granted,
        "iat": int(issued.timestamp()),
        "exp": int((issued + ttl).timestamp()),
        "jti": secrets.token_urlsafe(12),
    }
    bound = {"employee": employee, "request": request}
    payload.update({name: value for name, value in bound.items() if value is not None})
    return jwt.encode(payload, key, algorithm=ALGORITHM)


class JwtTokenVerifier:
    """The MCP SDK's ``TokenVerifier``: checks every claim, or returns ``None``."""

    def __init__(self, key: bytes, *, audience: str = AUDIENCE, issuer: str = ISSUER) -> None:
        self._key = key
        self._audience = audience
        self._issuer = issuer

    async def verify_token(self, token: str) -> AccessToken | None:
        """The token's subject and known roles, or None if any check fails."""
        try:
            claims = jwt.decode(
                token,
                self._key,
                algorithms=[ALGORITHM],
                audience=self._audience,
                issuer=self._issuer,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.PyJWTError:
            return None
        subject, roles = claims.get("sub"), claims.get("roles")
        if not isinstance(subject, str) or not subject.strip():
            return None
        if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
            return None
        return AccessToken(
            token=token,
            client_id=subject,
            subject=subject,
            scopes=[r for r in roles if r in ROLES],
            expires_at=int(claims["exp"]),
            claims={n: claims[n] for n in ("iss", "aud", *_RUN_CLAIMS) if n in claims},
        )
