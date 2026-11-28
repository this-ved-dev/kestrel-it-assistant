"""Local tokens for the MCP server (brief section 4.4): HS256 JWTs with roles, checked fully.

Every call must present a token with our issuer and audience that hasn't expired. The SDK
turns a ``None`` from the verifier into a 401; roles become the token's scopes, which each
tool checks for itself.
"""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from kestrel.errors import ConfigurationError
from kestrel.mcp_server.auth import (
    AUDIENCE,
    ISSUER,
    READ_ROLE,
    WRITE_ROLE,
    JwtTokenVerifier,
    decode_signing_key,
    issue_token,
)

KEY = b"k" * 32
NOW = datetime.now(UTC)


def verify(token: str, key: bytes = KEY):  # type: ignore[no-untyped-def]
    return asyncio.run(JwtTokenVerifier(key).verify_token(token))


def claims(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "kestrel-agent",
        "roles": [READ_ROLE],
        "iat": int(NOW.timestamp()),
        "exp": int((NOW + timedelta(minutes=5)).timestamp()),
    }
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


class TestIssueAndVerify:
    def test_a_fresh_token_carries_its_subject_and_roles(self) -> None:
        token = issue_token(KEY, subject="kestrel-agent", roles=[READ_ROLE, WRITE_ROLE], now=NOW)

        access = verify(token)

        assert access is not None
        assert access.client_id == access.subject == "kestrel-agent"
        assert access.scopes == [READ_ROLE, WRITE_ROLE]
        assert access.expires_at == int((NOW + timedelta(minutes=15)).timestamp())
        assert access.claims == {"iss": ISSUER, "aud": AUDIENCE}

    def test_tokens_are_short_lived_by_default(self) -> None:
        token = issue_token(KEY, subject="a", roles=[READ_ROLE], now=NOW)

        payload = jwt.decode(token, KEY, algorithms=["HS256"], audience=AUDIENCE)
        assert payload["exp"] - payload["iat"] == 15 * 60
        assert payload["jti"]

    def test_unknown_roles_are_refused_when_issuing(self) -> None:
        with pytest.raises(ValueError, match="Admin"):
            issue_token(KEY, subject="a", roles=["Admin"], now=NOW)

    def test_a_subject_is_required(self) -> None:
        with pytest.raises(ValueError, match="subject"):
            issue_token(KEY, subject=" ", roles=[READ_ROLE], now=NOW)


class TestRejections:
    def test_expired(self) -> None:
        token = issue_token(KEY, subject="a", roles=[READ_ROLE], now=NOW - timedelta(hours=1))
        assert verify(token) is None

    def test_wrong_audience(self) -> None:
        token = issue_token(KEY, subject="a", roles=[READ_ROLE], now=NOW, audience="other")
        assert verify(token) is None

    def test_wrong_issuer(self) -> None:
        assert verify(jwt.encode(claims(iss="someone-else"), KEY, algorithm="HS256")) is None

    def test_signed_with_another_key(self) -> None:
        token = issue_token(b"x" * 32, subject="a", roles=[READ_ROLE], now=NOW)
        assert verify(token) is None

    @pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")
    def test_another_algorithm_with_the_same_key(self) -> None:
        assert verify(jwt.encode(claims(), KEY, algorithm="HS512")) is None

    def test_an_unsigned_token(self) -> None:
        assert verify(jwt.encode(claims(), None, algorithm="none")) is None

    @pytest.mark.parametrize("missing", ["exp", "iat", "sub", "roles", "iss", "aud"])
    def test_a_missing_claim(self, missing: str) -> None:
        payload = claims()
        del payload[missing]
        assert verify(jwt.encode(payload, KEY, algorithm="HS256")) is None

    @pytest.mark.parametrize("roles", ["Tools.Read", [1], {"r": 1}])
    def test_roles_that_are_not_a_list_of_strings(self, roles: object) -> None:
        assert verify(jwt.encode(claims(roles=roles), KEY, algorithm="HS256")) is None

    def test_garbage(self) -> None:
        assert verify("not.a.jwt") is None
        assert verify("") is None

    def test_unknown_roles_grant_nothing(self) -> None:
        access = verify(jwt.encode(claims(roles=["Admin", READ_ROLE]), KEY, algorithm="HS256"))

        assert access is not None and access.scopes == [READ_ROLE]


class TestSigningKey:
    def test_a_base64url_key_of_at_least_32_bytes(self) -> None:
        raw = bytes(range(48))
        encoded = base64.urlsafe_b64encode(raw).decode().rstrip("=")

        assert decode_signing_key(encoded) == raw

    @pytest.mark.parametrize("value", ["", "short", "!!!not-base64!!!" * 4])
    def test_a_bad_key_is_refused_without_echoing_it(self, value: str) -> None:
        with pytest.raises(ConfigurationError) as caught:
            decode_signing_key(value)

        assert "KESTREL_MCP_SIGNING_KEY" in str(caught.value)
        if value:
            assert value not in str(caught.value)
