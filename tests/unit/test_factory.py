"""The composition root: adapters chosen by settings, wired once, nothing hard-coded."""

from __future__ import annotations

import base64
from datetime import date
from pathlib import Path

import pytest

from kestrel.adapters.cassette.model import CassetteModel
from kestrel.adapters.clock import FixedClock, SystemClock
from kestrel.adapters.fake.model import FakeModel
from kestrel.adapters.foundry.claude import FoundryModelProvider
from kestrel.config import Settings
from kestrel.domain.models import RequestType
from kestrel.domain.requests import NewRequest
from kestrel.errors import ConfigurationError
from kestrel.factory import build_container, build_index, build_token_issuer, build_token_verifier
from kestrel.ports.models import ModelProvider
from kestrel.ports.records import (
    AssetInventory,
    ConversationDirectory,
    EmployeeDirectory,
    RecordAccess,
    TicketingSystem,
)
from kestrel.ports.retrieval import PolicyRetriever
from tests.factories import line, request

ROOT = Path(__file__).resolve().parents[2]
OFFLINE = {
    "KESTREL_LLM_PROVIDER": "fake",
    "KESTREL_RECORDS": "memory",
    "KESTREL_VECTOR_STORE": "memory",
    "KESTREL_RETRIEVAL_MODELS": "fake",
}
KEY = "sk-not-a-real-key"


def settings(tmp_path: Path, **env: str) -> Settings:
    return Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **env}, ROOT)


def new_request(key: str = "k1") -> NewRequest:
    return NewRequest(
        employee_id="KES-1001",
        conversation_id="conv-1",
        summary="Second monitor",
        idempotency_key=key,
        request_type=RequestType.IN_BUNDLE_REQUEST,
        request=request(line("MON-27"), employee_id="KES-1001"),
    )


class TestOffline:
    def test_every_port_is_wired(self, tmp_path: Path) -> None:
        with build_container(settings(tmp_path, **OFFLINE), environ={}) as c:
            assert isinstance(c.directory, EmployeeDirectory)
            assert isinstance(c.inventory, AssetInventory)
            assert isinstance(c.ticketing, TicketingSystem)
            assert isinstance(c.retriever, PolicyRetriever)
            assert isinstance(c.model_provider, ModelProvider)
            assert isinstance(c.model_provider, FakeModel)
            assert len(c.directory.all()) == 20
            assert isinstance(c.conversations, ConversationDirectory)
            assert isinstance(c.records, RecordAccess)

    def test_record_access_shares_the_containers_records(self, tmp_path: Path) -> None:
        with build_container(settings(tmp_path, **OFFLINE), environ={}) as c:
            c.conversations.bind("conv-1", "KES-1001")
            number = c.ticketing.create(new_request()).request_number

            with c.records.reading() as read:
                assert read.conversations.employee_of("conv-1") == "KES-1001"
                assert read.requests.get(number) is not None

    def test_retrieval_is_indexed_and_filtered(self, tmp_path: Path) -> None:
        with build_container(settings(tmp_path, **OFFLINE), environ={}) as c:
            standard = c.retriever.retrieve("executive laptop refresh", "KES-1001", "policy_all")

            assert c.index_report.added == len(c.index_report.chunks) > 0
            assert c.quarantined == ("equipment_standard_2023.md",)
            assert not [p for p in standard.passages if p.chunk.section_code.startswith("EX-")]

    def test_the_ledger_is_in_memory(self, tmp_path: Path) -> None:
        from kestrel.adapters.memory.ledger import InMemoryDecisionLedger

        with build_container(settings(tmp_path, **OFFLINE), environ={}) as c:
            assert isinstance(c.ledger, InMemoryDecisionLedger) and c.ledger.entries() == []

    def test_the_queue_is_in_memory(self, tmp_path: Path) -> None:
        from kestrel.adapters.memory.queue import InMemoryWorkQueue

        with build_container(settings(tmp_path, **OFFLINE), environ={}) as c:
            assert isinstance(c.queue, InMemoryWorkQueue) and c.queue.jobs() == []

    def test_writes_nothing_to_disk(self, tmp_path: Path) -> None:
        with build_container(settings(tmp_path, **OFFLINE), environ={}):
            pass

        assert list(tmp_path.iterdir()) == []


class TestClock:
    def test_system_clock_by_default(self, tmp_path: Path) -> None:
        with build_container(settings(tmp_path, **OFFLINE), environ={}) as c:
            assert isinstance(c.clock, SystemClock)

    def test_a_fixed_as_of_date_for_demos_and_evaluation(self, tmp_path: Path) -> None:
        s = settings(tmp_path, **OFFLINE, KESTREL_AS_OF="2026-11-27")

        with build_container(s, environ={}) as c:
            assert isinstance(c.clock, FixedClock)
            assert c.clock.today() == date(2026, 11, 27)


class TestFoundry:
    def test_the_key_is_read_from_the_environment_only_here(self, tmp_path: Path) -> None:
        s = settings(tmp_path, **{**OFFLINE, "KESTREL_LLM_PROVIDER": "foundry"})
        env = {"ANTHROPIC_FOUNDRY_API_KEY": KEY, "ANTHROPIC_FOUNDRY_RESOURCE": "res-x"}

        with build_container(s, environ=env) as c:
            assert isinstance(c.model_provider, FoundryModelProvider)
            assert KEY not in repr(c.settings)

    @pytest.mark.parametrize("missing", ["ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_RESOURCE"])
    def test_a_missing_credential_is_named_but_never_echoed(
        self, tmp_path: Path, missing: str
    ) -> None:
        s = settings(tmp_path, **{**OFFLINE, "KESTREL_LLM_PROVIDER": "foundry"})
        env = {"ANTHROPIC_FOUNDRY_API_KEY": KEY, "ANTHROPIC_FOUNDRY_RESOURCE": "res-x"}
        del env[missing]

        with pytest.raises(ConfigurationError, match=missing) as excinfo:
            build_container(s, environ=env)

        assert KEY not in str(excinfo.value)


class TestCassettes:
    def test_replay_needs_no_credentials_and_calls_no_model(self, tmp_path: Path) -> None:
        s = settings(
            tmp_path,
            **{**OFFLINE, "KESTREL_LLM_PROVIDER": "replay"},
            KESTREL_CASSETTE_DIR=str(tmp_path / "cassettes"),
        )

        with build_container(s, environ={}) as c:
            assert isinstance(c.model_provider, CassetteModel)
            assert c.model_provider.inner is None
            assert c.model_provider.directory == tmp_path / "cassettes"

    def test_recording_wraps_foundry(self, tmp_path: Path) -> None:
        s = settings(tmp_path, **{**OFFLINE, "KESTREL_LLM_PROVIDER": "record"})
        env = {"ANTHROPIC_FOUNDRY_API_KEY": KEY, "ANTHROPIC_FOUNDRY_RESOURCE": "res-x"}

        with build_container(s, environ=env) as c:
            assert isinstance(c.model_provider, CassetteModel)
            assert isinstance(c.model_provider.inner, FoundryModelProvider)
            assert c.model_provider.directory == ROOT / "tests" / "cassettes"
            assert KEY not in repr(c.model_provider)

    def test_recording_needs_the_foundry_credentials(self, tmp_path: Path) -> None:
        s = settings(tmp_path, **{**OFFLINE, "KESTREL_LLM_PROVIDER": "record"})

        with pytest.raises(ConfigurationError, match="ANTHROPIC_FOUNDRY_API_KEY"):
            build_container(s, environ={})


class TestSqliteAndChroma:
    def local(self, tmp_path: Path) -> Settings:
        return settings(
            tmp_path,
            KESTREL_LLM_PROVIDER="fake",
            KESTREL_RECORDS="sqlite",
            KESTREL_VECTOR_STORE="chroma",
            KESTREL_RETRIEVAL_MODELS="fake",
        )

    def test_first_start_seeds_and_indexes_under_the_data_directory(self, tmp_path: Path) -> None:
        with build_container(self.local(tmp_path), environ={}) as c:
            assert len(c.directory.all()) == 20
            assert c.index_report.added == len(c.index_report.chunks)

        assert (tmp_path / "kestrel.db").is_file()
        assert (tmp_path / "chroma").is_dir()

    def test_a_restart_keeps_requests_and_re_embeds_nothing(self, tmp_path: Path) -> None:
        with build_container(self.local(tmp_path), environ={}) as c:
            number = c.ticketing.create(new_request()).request_number

        with build_container(self.local(tmp_path), environ={}) as c:
            record = c.ticketing.get(number)
            assert record is not None and record.summary == "Second monitor"
            assert c.index_report.added == c.index_report.updated == 0
            assert c.index_report.unchanged == len(c.index_report.chunks)

    def test_the_ledger_survives_a_restart(self, tmp_path: Path) -> None:
        from tests.contract.test_decision_ledger import draft

        with build_container(self.local(tmp_path), environ={}) as c:
            written = c.ledger.append(draft())

        with build_container(self.local(tmp_path), environ={}) as c:
            assert c.ledger.entries() == [written]

    def test_queued_work_survives_a_restart(self, tmp_path: Path) -> None:
        with build_container(self.local(tmp_path), environ={}) as c:
            job = c.queue.enqueue("decide", "decide:REQ-000001", {"request_number": "REQ-000001"})

        with build_container(self.local(tmp_path), environ={}) as c:
            assert c.queue.jobs() == [job]

    def test_record_access_reads_the_same_database(self, tmp_path: Path) -> None:
        with build_container(self.local(tmp_path), environ={}) as c:
            c.conversations.bind("conv-1", "KES-1001")
            number = c.ticketing.create(new_request()).request_number

            with c.records.reading() as read:
                assert read.conversations.employee_of("conv-1") == "KES-1001"
                assert read.requests.get(number) is not None


def test_build_index_alone_reports_what_changed(tmp_path: Path) -> None:
    s = settings(tmp_path, KESTREL_VECTOR_STORE="chroma", KESTREL_RETRIEVAL_MODELS="fake")

    first = build_index(s)
    second = build_index(s)

    assert first.report.added == len(first.report.chunks) > 0
    assert second.report.added == second.report.updated == second.report.removed == 0
    assert first.fingerprint == second.fingerprint and len(first.fingerprint) == 12


class TestAnswerer:
    def test_the_grounded_answerer_is_wired_with_the_conversation_role(
        self, tmp_path: Path
    ) -> None:
        with build_container(settings(tmp_path, **OFFLINE), environ={}) as c:
            assert c.answerer.call == c.models.resolve("conversation").call
            assert c.answerer.template.template_id == "grounded_answer.v3"

    def test_a_fake_responder_can_be_supplied_for_offline_evaluation(self, tmp_path: Path) -> None:
        refuse = '{"answerable": "no", "statements": []}'

        with build_container(
            settings(tmp_path, **OFFLINE), environ={}, fake_responder=lambda prompt: refuse
        ) as c:
            outcome = c.answerer.answer("laptop refresh", "KES-1001", "policy_all")

        assert outcome.refusal == "model_not_answerable"

    def test_a_responder_needs_the_fake_provider(self, tmp_path: Path) -> None:
        s = settings(tmp_path, **{**OFFLINE, "KESTREL_LLM_PROVIDER": "foundry"})
        env = {"ANTHROPIC_FOUNDRY_API_KEY": KEY, "ANTHROPIC_FOUNDRY_RESOURCE": "res-x"}

        with pytest.raises(ConfigurationError, match="fake"):
            build_container(s, environ=env, fake_responder=lambda prompt: "{}")


class TestMcpTokens:
    KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()  # a throwaway test key

    def test_the_signing_key_is_read_from_the_environment_only_here(self) -> None:
        import asyncio

        from kestrel.mcp_server.auth import READ_ROLE

        environ = {"KESTREL_MCP_SIGNING_KEY": self.KEY}
        token = build_token_issuer(environ)(subject="kestrel-agent", roles=[READ_ROLE])

        access = asyncio.run(build_token_verifier(environ).verify_token(token))
        assert access is not None and access.scopes == [READ_ROLE]

    def test_a_missing_key_names_the_variable_and_the_setup_step(self) -> None:
        with pytest.raises(ConfigurationError, match=r"KESTREL_MCP_SIGNING_KEY.*scripts/keys.py"):
            build_token_verifier({})
