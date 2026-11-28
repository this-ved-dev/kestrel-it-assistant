"""The composition root: what each process gets, and where credentials are read."""

from __future__ import annotations

import asyncio
import base64
from datetime import date
from pathlib import Path

import pytest

from kestrel.adapters.clock import FixedClock, SystemClock
from kestrel.adapters.foundry.claude import FoundryModelProvider
from kestrel.adapters.sqlite.access import SqliteRecordAccess
from kestrel.adapters.sqlite.runs import SqliteRunStore
from kestrel.config import Settings
from kestrel.domain.models import RequestType
from kestrel.domain.requests import NewRequest
from kestrel.errors import ConfigurationError
from kestrel.factory import (
    build_clock,
    build_index,
    build_model_provider,
    build_token_issuer,
    build_token_verifier,
    loopback_url,
    prepare_database,
)
from kestrel.mcp_server.auth import READ_ROLE
from kestrel.orchestration.app_config import load_app_config
from tests.factories import line, request

ROOT = Path(__file__).resolve().parents[2]
FOUNDRY = {"KESTREL_LLM_PROVIDER": "foundry"}
CREDENTIALS = {"ANTHROPIC_FOUNDRY_API_KEY": "sk-not-a-real-key", "ANTHROPIC_FOUNDRY_RESOURCE": "r"}
SIGNING = {"KESTREL_MCP_SIGNING_KEY": base64.urlsafe_b64encode(bytes(range(32))).decode()}


def settings(tmp_path: Path, **env: str) -> Settings:
    return Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **env}, ROOT)


def new_request() -> NewRequest:
    return NewRequest(
        employee_id="KES-1001",
        conversation_id="web:k1",
        summary="Second monitor",
        idempotency_key="k1",
        request_type=RequestType.IN_BUNDLE_REQUEST,
        request=request(line("MON-27"), employee_id="KES-1001"),
    )


class TestClock:
    def test_the_system_clock_by_default(self, tmp_path: Path) -> None:
        assert isinstance(build_clock(settings(tmp_path)), SystemClock)

    def test_a_fixed_as_of_date_for_the_demo(self, tmp_path: Path) -> None:
        clock = build_clock(settings(tmp_path, KESTREL_AS_OF="2026-11-27"))

        assert isinstance(clock, FixedClock) and clock.today() == date(2026, 11, 27)


class TestFoundry:
    def test_the_key_is_read_from_the_environment_here_with_explicit_timeouts(
        self, tmp_path: Path
    ) -> None:
        agent = load_app_config(ROOT / "config" / "app.yaml").agent

        provider = build_model_provider(settings(tmp_path, **FOUNDRY), CREDENTIALS, agent)

        assert isinstance(provider, FoundryModelProvider)
        assert provider._client.timeout == agent.model_timeout_s  # noqa: SLF001
        assert provider._client.max_retries == agent.model_max_retries  # noqa: SLF001

    @pytest.mark.parametrize("missing", sorted(CREDENTIALS))
    def test_a_missing_credential_is_named_but_never_echoed(
        self, tmp_path: Path, missing: str
    ) -> None:
        env = {k: v for k, v in CREDENTIALS.items() if k != missing}

        with pytest.raises(ConfigurationError, match=missing) as excinfo:
            build_model_provider(settings(tmp_path, **FOUNDRY), env)

        assert "sk-not-a-real-key" not in str(excinfo.value)


class TestDatabase:
    def test_the_first_start_seeds_and_a_restart_keeps_what_was_stored(
        self, tmp_path: Path
    ) -> None:
        path = prepare_database(settings(tmp_path))
        record, _ = SqliteRunStore(path, SystemClock()).start(new_request())

        assert path == tmp_path / "kestrel.db"
        assert prepare_database(settings(tmp_path)) == path
        with SqliteRecordAccess(path, SystemClock()).reading() as view:
            assert len(view.directory.all()) == 20
            assert view.requests.get(record.request_number) is not None

    def test_memory_records_are_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="KESTREL_RECORDS=sqlite"):
            prepare_database(settings(tmp_path, KESTREL_RECORDS="memory"))


def test_the_index_embeds_once_and_a_restart_re_embeds_nothing(tmp_path: Path) -> None:
    s = settings(tmp_path, KESTREL_VECTOR_STORE="chroma", KESTREL_RETRIEVAL_MODELS="fake")

    first = build_index(s)
    second = build_index(s)

    assert first.report.added == len(first.report.chunks) > 0
    assert second.report.added == second.report.updated == second.report.removed == 0
    assert (tmp_path / "chroma").is_dir()
    assert first.fingerprint == second.fingerprint and len(first.fingerprint) == 12


class TestMcpTokens:
    def test_the_signing_key_is_read_from_the_environment_only_here(self) -> None:
        token = build_token_issuer(SIGNING)(subject="kestrel-agent", roles=[READ_ROLE])

        access = asyncio.run(build_token_verifier(SIGNING).verify_token(token))

        assert access is not None and access.scopes == [READ_ROLE]

    def test_a_missing_key_names_the_variable_and_the_setup_step(self) -> None:
        with pytest.raises(ConfigurationError, match=r"KESTREL_MCP_SIGNING_KEY.*scripts/keys.py"):
            build_token_verifier({})


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:8765/mcp",
        "http://localhost:8765/mcp",
        "http://example.com/mcp",
        "http://user@127.0.0.1:8765/mcp",
    ],
)
def test_the_mcp_url_must_be_plain_http_on_loopback(url: str) -> None:
    with pytest.raises(ConfigurationError, match="127.0.0.1"):
        loopback_url(url)
