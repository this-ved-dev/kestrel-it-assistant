"""The composition root: the only module that picks and wires adapters (ADR 0011).

Everything else depends on ports. Settings choose the adapters; YAML config supplies the
model registry and retrieval profiles. The Foundry key is read here, from the environment,
only to build the model client, and is never stored.

Heavy clients (torch, Chroma, the Anthropic SDK, the MCP SDK) are imported only when
selected, so the offline stack starts without them. The MCP signing key, like the Foundry
key, is read from the environment only here.
"""

from __future__ import annotations

import functools
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from kestrel.adapters.clock import FixedClock, SystemClock
from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.adapters.fake.retrieval import HashingEmbedder, OverlapReranker
from kestrel.adapters.files.entitlements import YamlEntitlementCatalog
from kestrel.adapters.keyword.substring import SubstringKeywordIndex
from kestrel.adapters.memory.access import InMemoryRecordAccess
from kestrel.adapters.memory.ledger import InMemoryDecisionLedger
from kestrel.adapters.memory.queue import InMemoryWorkQueue
from kestrel.adapters.memory.records import (
    InMemoryAssetInventory,
    InMemoryConversationDirectory,
    InMemoryEmployeeDirectory,
    InMemoryTicketingSystem,
)
from kestrel.adapters.memory.traces import InMemoryTraceStore
from kestrel.adapters.memory.vector_store import InMemoryVectorStore
from kestrel.adapters.sqlite.access import SqliteRecordAccess
from kestrel.adapters.sqlite.ledger import SqliteDecisionLedger
from kestrel.adapters.sqlite.queue import SqliteWorkQueue
from kestrel.adapters.sqlite.records import (
    SqliteAssetInventory,
    SqliteConversationDirectory,
    SqliteEmployeeDirectory,
    SqliteTicketingSystem,
    connect,
    create_schema,
    initialise_database,
)
from kestrel.adapters.sqlite.runs import SqliteRunStore
from kestrel.adapters.sqlite.traces import SqliteTraceStore
from kestrel.adapters.views import DirectoryThroughAccess
from kestrel.config import Settings
from kestrel.data.dataset import load_dataset
from kestrel.domain.entitlements import Entitlements
from kestrel.domain.llm import CallSettings, LLMResult
from kestrel.domain.models import RequestType
from kestrel.domain.prompts import Prompt
from kestrel.domain.queue import DECIDE, RetryPolicy
from kestrel.domain.requests import RequestStatus
from kestrel.errors import ConfigurationError
from kestrel.orchestration.app_config import (
    DEFAULT_AGENT,
    AgentSettings,
    AppConfig,
    load_app_config,
)
from kestrel.orchestration.classifier import ROUTER_TEMPLATE_ID, ModelTurnClassifier
from kestrel.orchestration.extractor import EXTRACTOR_TEMPLATE_ID, Extractor
from kestrel.orchestration.model_registry import ModelRegistry
from kestrel.orchestration.pipelines import DecisionPipeline
from kestrel.orchestration.pipelines.grounded_answer import POLICY_PROFILE, GroundedAnswerPipeline
from kestrel.orchestration.pipelines.guarded_handoff import GuardedHandoffPipeline
from kestrel.orchestration.pipelines.lookup import LookupPipeline
from kestrel.orchestration.pipelines.react_reflect import (
    CRITIC_TEMPLATE_ID as REACT_CRITIC_TEMPLATE_ID,
)
from kestrel.orchestration.pipelines.react_reflect import (
    REACT_TEMPLATE_ID,
    ReactReflectPipeline,
)
from kestrel.orchestration.pipelines.rules_first import RulesFirstPipeline
from kestrel.orchestration.router import Router
from kestrel.orchestration.tools import SyncTools
from kestrel.ports.clock import Clock
from kestrel.ports.ledger import DecisionLedger
from kestrel.ports.models import ModelProvider
from kestrel.ports.queue import WorkQueue
from kestrel.ports.records import (
    AssetInventory,
    ConversationDirectory,
    EmployeeDirectory,
    EntitlementCatalog,
    RecordAccess,
    TicketingSystem,
)
from kestrel.ports.retrieval import Embedder, KeywordIndex, PolicyRetriever, Reranker, VectorStore
from kestrel.ports.traces import TraceStore
from kestrel.prompting import load_template
from kestrel.retrieval.answering import GroundedAnswerer
from kestrel.retrieval.corpus import corpus_fingerprint, load_documents, quarantine_superseded
from kestrel.retrieval.generation import EVIDENCE_TEMPLATE_ID
from kestrel.retrieval.indexing import IndexReport, sync_index
from kestrel.retrieval.profiles import load_models, load_profiles
from kestrel.retrieval.retriever import HybridPolicyRetriever

if TYPE_CHECKING:
    from fastapi import FastAPI
    from opentelemetry.sdk.trace import TracerProvider

    from kestrel.api.app import OwnedRequest
    from kestrel.mcp_server.auth import JwtTokenVerifier
    from kestrel.mcp_server.functions import EquipmentFunctions
    from kestrel.mcp_server.tools import ToolDeps
    from kestrel.orchestration.conversation_graph import ConversationGraph
    from kestrel.orchestration.decision_graph import DecisionGraph, ReviewerTools
    from kestrel.service import Service as AppService
    from kestrel.worker.worker import Handler

KEY_VARIABLE = "ANTHROPIC_FOUNDRY_API_KEY"
RESOURCE_VARIABLE = "ANTHROPIC_FOUNDRY_RESOURCE"
CHROMA_COLLECTION = "kestrel-policy"
DEMO_TIME = time(9, 0, tzinfo=UTC)


@dataclass(frozen=True)
class PolicyIndex:
    """The synced policy index."""

    store: VectorStore
    keyword_index: KeywordIndex
    embedder: Embedder
    report: IndexReport
    quarantined: tuple[str, ...]
    fingerprint: str


@dataclass
class Container:
    """Every port, wired. Use as a context manager so the database closes."""

    settings: Settings
    clock: Clock
    directory: EmployeeDirectory
    inventory: AssetInventory
    entitlements: EntitlementCatalog
    ticketing: TicketingSystem
    conversations: ConversationDirectory
    records: RecordAccess
    models: ModelRegistry
    model_provider: ModelProvider
    retriever: PolicyRetriever
    index: PolicyIndex
    answerer: GroundedAnswerer
    ledger: DecisionLedger
    queue: WorkQueue
    app: AppConfig
    traces: TraceStore
    _connection: sqlite3.Connection | None = field(default=None, repr=False)

    @property
    def index_report(self) -> IndexReport:
        """What the startup sync embedded, updated and removed."""
        return self.index.report

    @property
    def quarantined(self) -> tuple[str, ...]:
        """Superseded policy files left out of the index."""
        return self.index.quarantined

    def close(self) -> None:
        """Close the SQLite connection, if any."""
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> Container:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def build_container(
    settings: Settings,
    *,
    environ: Mapping[str, str],
    fake_responder: Callable[[Prompt], str | FakeReply] | None = None,
    with_model: bool = True,
) -> Container:
    """Wire every port from settings.

    Args:
        settings: Validated settings.
        environ: Where the Foundry credentials are read from (usually ``os.environ``).
        fake_responder: Computes fake-model replies from the prompt (offline evaluation).
            Only allowed with ``KESTREL_LLM_PROVIDER=fake``.
        with_model: False for a process that calls no model (the MCP server).
            :func:`build_model_provider` is then never called, so no credential is read
            or needed, and the container's provider refuses every call.

    Raises:
        ConfigurationError: If the configuration is invalid or a credential is missing.
    """
    if fake_responder is not None and settings.llm_provider != "fake":
        raise ConfigurationError("a fake responder needs KESTREL_LLM_PROVIDER=fake")
    if fake_responder is not None and not with_model:
        raise ConfigurationError("a fake responder needs a container with a model")
    clock = build_clock(settings)
    models = ModelRegistry.from_yaml(settings.models_config)
    app = load_app_config(settings.app_config)
    provider = build_model_provider(settings, environ, app.agent) if with_model else NoModel()
    if isinstance(provider, FakeModel):
        provider.responder = fake_responder
    catalog = YamlEntitlementCatalog(settings.policy_dir / "entitlements.yaml")
    records = _records(settings, clock)
    directory, inventory, ticketing = records.directory, records.inventory, records.ticketing
    index = build_index(settings)
    retriever = HybridPolicyRetriever(
        directory=DirectoryThroughAccess(records.access),  # safe from tool threads
        catalog=catalog,
        embedder=index.embedder,
        store=index.store,
        keyword_index=index.keyword_index,
        reranker=_reranker(settings),
        profiles=load_profiles(settings.retrieval_config),
        corpus_fingerprint=index.fingerprint,
    )
    conversation = models.resolve("conversation")
    answerer = GroundedAnswerer(
        retriever=retriever,
        provider=provider,
        call=conversation.call,
        prices=conversation.model.prices,
        template=load_template(settings.prompts_dir, EVIDENCE_TEMPLATE_ID),
    )
    return Container(
        settings=settings,
        clock=clock,
        directory=directory,
        inventory=inventory,
        entitlements=catalog,
        ticketing=ticketing,
        conversations=records.conversations,
        records=records.access,
        models=models,
        model_provider=provider,
        retriever=retriever,
        index=index,
        answerer=answerer,
        ledger=_ledger(settings),
        queue=_queue(settings, clock, app.queue.retry),
        app=app,
        traces=build_trace_store(settings),
        _connection=records.connection,
    )


def build_clock(settings: Settings) -> Clock:
    """A fixed clock at 09:00 UTC on ``as_of`` when set, else the system clock."""
    if settings.as_of is None:
        return SystemClock()
    return FixedClock(datetime.combine(settings.as_of, DEMO_TIME))


def build_model_provider(
    settings: Settings, environ: Mapping[str, str], agent: AgentSettings = DEFAULT_AGENT
) -> ModelProvider:
    """The fake model, or Claude on Foundry (key read here only), with ``agent``'s timeouts."""
    if settings.llm_provider == "fake":
        return FakeModel()
    from kestrel.adapters.foundry.claude import foundry_provider

    missing = [name for name in (KEY_VARIABLE, RESOURCE_VARIABLE) if not environ.get(name)]
    if missing:
        raise ConfigurationError(
            f"{', '.join(missing)} not set; put it in .env, or use KESTREL_LLM_PROVIDER=fake"
        )
    return foundry_provider(
        api_key=environ[KEY_VARIABLE],
        resource=environ[RESOURCE_VARIABLE],
        timeout_s=agent.model_timeout_s,
        max_retries=agent.model_max_retries,
    )


class NoModel:
    """The provider of a container built without a model: every call is refused."""

    def complete(self, prompt: Prompt, call: CallSettings) -> LLMResult:
        """Refuse: this process was wired to call no model."""
        raise ConfigurationError("this container was built without a model (with_model=False)")


def build_tool_deps(container: Container) -> ToolDeps:
    """What the MCP tools need, from a built container."""
    from kestrel.mcp_server.tools import ToolDeps

    return ToolDeps(
        records=container.records,
        retriever=container.retriever,
        entitlements=container.entitlements,
        clock=container.clock,
        profiles=tuple(load_profiles(container.settings.retrieval_config)),
        signoff_required=container.app.denial_signoff_required,
    )


@dataclass(frozen=True)
class Orchestration:
    """The router, the extractor and the pipelines, wired for one container."""

    router: Router
    extractor: Extractor
    grounded_answer: GroundedAnswerPipeline
    lookup: LookupPipeline
    rules_first: RulesFirstPipeline
    entitlements: Entitlements


def build_orchestration(container: Container, tools: SyncTools) -> Orchestration:
    """Wire the orchestration pieces. ``tools`` is how they reach records (MCP)."""
    settings, app = container.settings, container.app
    entitlements = container.entitlements.entitlements()
    router_role = container.models.resolve("router")
    extractor_role = container.models.resolve("extractor")
    names = {e.employee_id: e.name for e in container.directory.all()}
    return Orchestration(
        router=Router(
            names=names,
            classifier=ModelTurnClassifier(
                provider=container.model_provider,
                call=router_role.call,
                prices=router_role.model.prices,
                template=load_template(settings.prompts_dir, ROUTER_TEMPLATE_ID),
            ),
            thresholds=app.route,
        ),
        extractor=Extractor(
            provider=container.model_provider,
            call=extractor_role.call,
            prices=extractor_role.model.prices,
            template=load_template(settings.prompts_dir, EXTRACTOR_TEMPLATE_ID),
            entitlements=entitlements,
        ),
        grounded_answer=GroundedAnswerPipeline(container.answerer, POLICY_PROFILE),
        lookup=LookupPipeline(tools=tools, entitlements=entitlements),
        rules_first=RulesFirstPipeline(
            tools=tools, entitlements=entitlements, limits=app.gate_limits(entitlements)
        ),
        entitlements=entitlements,
    )


def build_agent_tools(url: str, environ: Mapping[str, str]) -> SyncTools:
    """The agent's tools: MCP at ``url`` with ``Tools.Read`` and ``Decisions.Write`` tokens.

    A fresh short-lived token is signed for every call; none is stored.
    """
    from kestrel.adapters.mcp_client.gateway import McpToolGateway
    from kestrel.mcp_server.auth import READ_ROLE, WRITE_ROLE
    from kestrel.orchestration.decision_graph import AGENT

    issue = build_token_issuer(environ)
    return SyncTools(
        McpToolGateway(url, token=lambda: issue(subject=AGENT, roles=[READ_ROLE, WRITE_ROLE]))
    )


def build_reviewer_tools(url: str, environ: Mapping[str, str]) -> ReviewerTools:
    """Tools that act as one reviewer: a ``Reviews.Write`` token whose subject is them.

    Call it only for a reviewer the API has checked; the server checks again.
    """
    from kestrel.adapters.mcp_client.gateway import McpToolGateway
    from kestrel.mcp_server.auth import REVIEW_ROLE

    issue = build_token_issuer(environ)

    def for_reviewer(reviewer_id: str) -> SyncTools:
        return SyncTools(
            McpToolGateway(url, token=lambda: issue(subject=reviewer_id, roles=[REVIEW_ROLE]))
        )

    return for_reviewer


@contextmanager
def open_checkpointer(settings: Settings) -> Iterator[Any]:
    """LangGraph's checkpointer: SQLite under ``data_dir`` with SQLite records, else memory.

    Memory records live in one process, so their paused runs do too.
    """
    if settings.records != "sqlite":
        from langgraph.checkpoint.memory import InMemorySaver

        yield InMemorySaver()
        return
    from langgraph.checkpoint.sqlite import SqliteSaver

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.checkpoints_path, check_same_thread=False)
    try:
        saver = SqliteSaver(conn)
        saver.setup()
        yield saver
    finally:
        conn.close()


def build_pipelines(container: Container, tools: SyncTools) -> dict[str, DecisionPipeline]:
    """The decision pipelines by name (``domain.routing.decision_pipeline`` picks one).

    A new pipeline is added here and gets a case in ``tests/orchestration/pipeline_cases``.
    """
    entitlements = container.entitlements.entitlements()
    return {
        "rules_first": RulesFirstPipeline(
            tools=tools,
            entitlements=entitlements,
            limits=container.app.gate_limits(entitlements),
        ),
        "guarded_handoff": GuardedHandoffPipeline(entitlements.clauses),
        "react_reflect": ReactReflectPipeline(
            tools=tools,
            provider=container.model_provider,
            decider=container.models.resolve("decider"),
            critic=container.models.resolve("critic"),
            react_template=load_template(container.settings.prompts_dir, REACT_TEMPLATE_ID),
            critic_template=load_template(container.settings.prompts_dir, REACT_CRITIC_TEMPLATE_ID),
            entitlements=entitlements,
            documents=tuple(
                quarantine_superseded(load_documents(container.settings.policy_dir))[0]
            ),
            limits=container.app.gate_limits(entitlements),
            review_within=container.app.review_within,
        ),
    }


def build_decision_graph(
    container: Container, tools: SyncTools, reviewer_tools: ReviewerTools, checkpointer: Any
) -> DecisionGraph:
    """The decision graph for one container (records, ledger, clock and gate limits)."""
    from kestrel.orchestration.decision_graph import DecisionGraph

    return DecisionGraph(
        tools=tools,
        reviewer_tools=reviewer_tools,
        pipelines=build_pipelines(container, tools),
        ledger=container.ledger,
        clock=container.clock,
        checkpointer=checkpointer,
    )


def build_conversation_graph(
    container: Container, tools: SyncTools, checkpointer: Any
) -> ConversationGraph:
    """The conversation graph: router, extractor and answer pipelines, and the queue."""
    from kestrel.orchestration.clarifier import CLARIFIER_TEMPLATE_ID, Clarifier
    from kestrel.orchestration.conversation_graph import ConversationGraph

    parts = build_orchestration(container, tools)
    conversation_role = container.models.resolve("conversation")
    return ConversationGraph(
        router=parts.router,
        extractor=parts.extractor,
        grounded_answer=parts.grounded_answer,
        lookup=parts.lookup,
        clarifier=Clarifier(
            provider=container.model_provider,
            call=conversation_role.call,
            prices=conversation_role.model.prices,
            template=load_template(container.settings.prompts_dir, CLARIFIER_TEMPLATE_ID),
        ),
        tools=tools,
        queue=container.queue,
        entitlements=parts.entitlements,
        names=parts.router.names,
        checkpointer=checkpointer,
        max_questions=container.app.clarify_max_questions,
        review_within=container.app.review_within,
    )


@dataclass(frozen=True)
class Service:
    """The Conversation API and the graphs behind it, plus the worker's handlers."""

    app: FastAPI
    conversation: ConversationGraph
    decision: DecisionGraph
    handlers: Mapping[str, Handler]


def build_service(
    container: Container, *, mcp_url: str, environ: Mapping[str, str], checkpointer: Any
) -> Service:
    """Wire the API: both graphs share the checkpointer (their thread keys differ)."""
    from kestrel.api.app import ApiDeps, QueuedRequest, create_app
    from kestrel.api.auth import verify_client_token
    from kestrel.api.policy import POLICY_PAGE_PROFILE, PolicyLibrary
    from kestrel.orchestration.decision_graph import WAITING, decide_handler

    def review_queue() -> list[QueuedRequest]:
        waiting = [RequestStatus(status) for status in sorted(WAITING)]
        with container.records.reading() as records:
            found = records.requests.list_by_status(waiting)
        return [QueuedRequest(r.request_number, r.employee_id) for r in found]

    tools = build_agent_tools(mcp_url, environ)
    conversation = build_conversation_graph(container, tools, checkpointer)
    decision = build_decision_graph(
        container, tools, build_reviewer_tools(mcp_url, environ), checkpointer
    )
    key = _signing_key(environ)
    app = create_app(
        ApiDeps(
            # Routes run in FastAPI's threadpool: neither may share the container's connection.
            conversations=_conversations_for_threads(container),
            directory=DirectoryThroughAccess(container.records),
            clock=container.clock,
            conversation=conversation,
            decision=decision,
            tools=tools,
            verify_client=lambda token: verify_client_token(key, token),
            traces=container.traces,
            requests_of=_requests_of(container),
            review_within=container.app.review_within,
            review_queue=review_queue,
            policy=PolicyLibrary(
                documents=tuple(
                    quarantine_superseded(load_documents(container.settings.policy_dir))[0]
                ),
                entitlements=container.entitlements,
                profile=load_profiles(container.settings.retrieval_config)[POLICY_PAGE_PROFILE],
            ),
            # The request form: the queue opens a connection per call; the names are read
            # here, once, as the router's are.
            queue=container.queue,
            entitlements=container.entitlements,
            employee_names={e.employee_id: e.name for e in container.directory.all()},
            item_names={
                item.item_id: item.name
                for item in container.entitlements.entitlements().catalogue.values()
            },
        )
    )
    handlers = {DECIDE: decide_handler(decision)}
    return Service(app, conversation, decision, handlers)


LOOPBACK = "127.0.0.1"


def loopback_url(url: str) -> str:
    """``url`` if it is plain HTTP on 127.0.0.1, the only place our servers listen.

    The API and the worker sign agent and reviewer tokens for every tool call, so the MCP
    URL they are given must not lead off this machine.

    Raises:
        ConfigurationError: For any other scheme or host.
    """
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != LOOPBACK or parsed.username:
        raise ConfigurationError(f"must be an http://{LOOPBACK}:<port>/... URL, not {url!r}")
    return url


def start_tracing(settings: Settings, store: TraceStore) -> TracerProvider:
    """Trace to ``store`` (the Activity panel's), as the global provider (ADR 0037).

    Spans are written in the background about every half second. The caller shuts the
    provider down on exit, which writes the last batch.
    """
    from opentelemetry import trace

    from kestrel.telemetry.setup import build_tracer_provider
    from kestrel.telemetry.store import StoringSpanExporter

    provider = build_tracer_provider(
        environment=settings.env, exporter=StoringSpanExporter(store), batch=True
    )
    trace.set_tracer_provider(provider)
    return provider


def build_trace_store(settings: Settings) -> TraceStore:
    """The trace store: SQLite next to the records, or memory with memory records."""
    if settings.records == "memory":
        return InMemoryTraceStore()
    return SqliteTraceStore(settings.traces_path)


def _requests_of(container: Container) -> Callable[[str], list[OwnedRequest]]:
    """An employee's requests, read on a per-call connection (API threadpool safe)."""
    from kestrel.api.app import OwnedRequest

    def requests_of(employee_id: str) -> list[OwnedRequest]:
        with container.records.reading() as records:
            found = records.requests.list_for_employee(employee_id)
        return [
            OwnedRequest(
                r.request_number,
                r.conversation_id,
                private=r.request_type is RequestType.SENSITIVE,
            )
            for r in found
        ]

    return requests_of


class _ConversationsPerCall:
    """SQLite conversation bindings on a fresh connection per call, like the queue and ledger.

    The container's own directory holds one connection, usable only on the thread that
    opened it; this one is safe from any thread.
    """

    def __init__(self, path: Path, clock: Clock) -> None:
        self._path = path
        self._clock = clock

    def bind(self, conversation_id: str, employee_id: str) -> None:
        """Bind the conversation to the employee (see ``ConversationDirectory.bind``)."""
        with connect(self._path) as conn:
            SqliteConversationDirectory(conn, self._clock).bind(conversation_id, employee_id)

    def employee_of(self, conversation_id: str) -> str | None:
        """The bound employee, or None."""
        with connect(self._path) as conn:
            return SqliteConversationDirectory(conn, self._clock).employee_of(conversation_id)


def _conversations_for_threads(container: Container) -> ConversationDirectory:
    """The container's conversation directory, made safe to call from any thread."""
    if container.settings.records != "sqlite":
        return container.conversations  # a dict, bound with one atomic setdefault
    return _ConversationsPerCall(container.settings.database_path, container.clock)


def build_client_token_issuer(environ: Mapping[str, str]) -> Callable[..., str]:
    """Issues the UI's client tokens (keyword arguments of ``issue_client_token``)."""
    from kestrel.api.auth import issue_client_token

    return functools.partial(issue_client_token, _signing_key(environ))


def build_token_verifier(environ: Mapping[str, str]) -> JwtTokenVerifier:
    """The MCP server's token verifier, with the signing key read from ``environ`` here only."""
    from kestrel.mcp_server.auth import JwtTokenVerifier

    return JwtTokenVerifier(_signing_key(environ))


def build_token_issuer(environ: Mapping[str, str]) -> Callable[..., str]:
    """Issues local tokens (keyword arguments of :func:`~kestrel.mcp_server.auth.issue_token`)."""
    from kestrel.mcp_server.auth import issue_token

    return functools.partial(issue_token, _signing_key(environ))


def _signing_key(environ: Mapping[str, str]) -> bytes:
    from kestrel.mcp_server.auth import KEY_VARIABLE as name
    from kestrel.mcp_server.auth import decode_signing_key

    value = environ.get(name)
    if not value:
        raise ConfigurationError(
            f"{name} not set; run `uv run python scripts/keys.py` to generate it"
        )
    return decode_signing_key(value)


def build_index(settings: Settings) -> PolicyIndex:
    """Sync the policy index incrementally: quarantine superseded versions, embed changes."""
    kept, quarantined = quarantine_superseded(load_documents(settings.policy_dir))
    embedder = _embedder(settings)
    store = _vector_store(settings)
    report = sync_index(kept, embedder, store)
    keyword = SubstringKeywordIndex()
    keyword.index(report.chunks)
    return PolicyIndex(
        store=store,
        keyword_index=keyword,
        embedder=embedder,
        report=report,
        quarantined=tuple(quarantined),
        fingerprint=corpus_fingerprint(settings.policy_dir),
    )


@dataclass(frozen=True)
class _Records:
    connection: sqlite3.Connection | None
    directory: EmployeeDirectory
    inventory: AssetInventory
    ticketing: TicketingSystem
    conversations: ConversationDirectory
    access: RecordAccess


def _records(settings: Settings, clock: Clock) -> _Records:
    if settings.records == "memory":
        data = load_dataset(settings.seed_dir)
        directory = InMemoryEmployeeDirectory(data.employees)
        inventory = InMemoryAssetInventory(data.assets)
        ticketing = InMemoryTicketingSystem(clock)
        conversations = InMemoryConversationDirectory()
        access = InMemoryRecordAccess(
            directory=directory,
            inventory=inventory,
            ticketing=ticketing,
            conversations=conversations,
        )
        return _Records(None, directory, inventory, ticketing, conversations, access)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = connect(settings.database_path)
    initialise_database(conn, lambda: load_dataset(settings.seed_dir))  # reset reseeds
    return _Records(
        conn,
        SqliteEmployeeDirectory(conn),
        SqliteAssetInventory(conn),
        SqliteTicketingSystem(conn, clock),
        SqliteConversationDirectory(conn, clock),
        SqliteRecordAccess(settings.database_path, clock),
    )


def _ledger(settings: Settings) -> DecisionLedger:
    if settings.records == "memory":
        return InMemoryDecisionLedger()
    return SqliteDecisionLedger(settings.database_path)


def _queue(settings: Settings, clock: Clock, retry: RetryPolicy) -> WorkQueue:
    if settings.records == "memory":
        return InMemoryWorkQueue(clock, retry)
    return SqliteWorkQueue(settings.database_path, clock, retry)


@dataclass(frozen=True)
class Operations:
    """What operational scripts need: records, the queue and the ledger. No models."""

    clock: Clock
    ticketing: TicketingSystem
    queue: WorkQueue
    ledger: DecisionLedger
    app: AppConfig


@contextmanager
def build_operations(settings: Settings) -> Iterator[Operations]:
    """Open the local database for operational scripts (verify_ledger).

    Raises:
        ConfigurationError: Unless records are in SQLite (memory records belong to one
            process, so there is nothing for a script to operate on).
    """
    if settings.records != "sqlite":
        raise ConfigurationError("operational scripts need KESTREL_RECORDS=sqlite")
    clock = build_clock(settings)
    app = load_app_config(settings.app_config)
    conn = connect(settings.database_path)
    try:
        create_schema(conn)
        yield Operations(
            clock=clock,
            ticketing=SqliteTicketingSystem(conn, clock),
            queue=_queue(settings, clock, app.queue.retry),
            ledger=_ledger(settings),
            app=app,
        )
    finally:
        conn.close()


def build_equipment_functions(settings: Settings) -> EquipmentFunctions:
    """The four tools over the local database, for the MCP server's process.

    It builds no model and no vector index: the tools need neither, so that process holds
    no Foundry credential and loads no retrieval models. A new database is seeded once.

    Raises:
        ConfigurationError: Unless records are in SQLite (the tools and the app must share
            one database).
    """
    if settings.records != "sqlite":
        raise ConfigurationError("the four tools need KESTREL_RECORDS=sqlite")
    from kestrel.mcp_server.functions import EquipmentFunctions

    clock = build_clock(settings)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with closing(connect(settings.database_path)) as conn:
        initialise_database(conn, lambda: load_dataset(settings.seed_dir))
    return EquipmentFunctions(
        SqliteRecordAccess(settings.database_path, clock),
        SqliteRunStore(settings.database_path, clock),
        YamlEntitlementCatalog(settings.policy_dir / "entitlements.yaml"),
        clock,
    )


def build_app_service(
    settings: Settings, *, environ: Mapping[str, str], mcp_url: str
) -> AppService:
    """The application service for the Streamlit process (brief sections 4 and 7).

    It talks to the four tools only over MCP at ``mcp_url``, signing a fresh token for each
    call that names the run's employee and request. Run times, usage limits and draft
    lifetimes use the real clock; policy dates use ``as_of`` when it is set.

    With ``KESTREL_LLM_PROVIDER=fake`` every role is played by the offline model, which
    follows the real tool results, so the whole flow runs free.

    Raises:
        ConfigurationError: Unless records are in SQLite, ``mcp_url`` is on 127.0.0.1 and
            the MCP signing key (and, live, the Foundry credentials) are set.
    """
    from kestrel.adapters.fake.offline import respond
    from kestrel.adapters.mcp_client.run_tools import McpRunTools
    from kestrel.adapters.sqlite.runs import SqliteUsageLog
    from kestrel.agent.intake import INTAKE_TEMPLATE_ID, Intake
    from kestrel.agent.loop import AGENT_TEMPLATE_ID, CRITIC_TEMPLATE_ID, DecisionAgent
    from kestrel.service import Service

    if settings.records != "sqlite":
        raise ConfigurationError("the app needs KESTREL_RECORDS=sqlite")
    url = loopback_url(mcp_url)
    issue_token = build_token_issuer(environ)
    app = load_app_config(settings.app_config)
    provider = build_model_provider(settings, environ, app.agent)
    if isinstance(provider, FakeModel):
        provider.responder = respond
    clock, timer = build_clock(settings), SystemClock()
    models = ModelRegistry.from_yaml(settings.models_config)
    catalog = YamlEntitlementCatalog(settings.policy_dir / "entitlements.yaml")
    entitlements = catalog.entitlements()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with closing(connect(settings.database_path)) as conn:
        initialise_database(conn, lambda: load_dataset(settings.seed_dir))
    access = SqliteRecordAccess(settings.database_path, clock)
    documents, _ = quarantine_superseded(load_documents(settings.policy_dir))

    def tools_for(employee_id: str, request_number: str) -> McpRunTools:
        return McpRunTools(
            url=url,
            issue_token=issue_token,
            employee_id=employee_id,
            request_number=request_number,
            timeout_s=app.agent.tool_timeout_s,
        )

    return Service(
        records=access,
        runs=SqliteRunStore(settings.database_path, clock, timer=timer),
        usage=SqliteUsageLog(settings.database_path, timer),
        entitlements=entitlements,
        intake=Intake(
            provider=provider,
            role=models.resolve("intake"),
            template=load_template(settings.prompts_dir, INTAKE_TEMPLATE_ID),
            entitlements=entitlements,
        ),
        agent=DecisionAgent(
            provider=provider,
            decider=models.resolve("decider"),
            critic=models.resolve("critic"),
            template=load_template(settings.prompts_dir, AGENT_TEMPLATE_ID),
            critic_template=load_template(settings.prompts_dir, CRITIC_TEMPLATE_ID),
            entitlements=entitlements,
            documents=tuple(documents),
            settings=app.agent,
            cost_ceiling_usd=app.run_cost_ceiling_usd,
        ),
        answerer=_answerer(settings, access, catalog, provider, models),
        tools_for=tools_for,
        limits=app.gate_limits(entitlements),
        settings=app.service,
        review_within=app.review_within,
        run_deadline_s=app.agent.run_deadline_s,
        clock=clock,
        timer=timer,
    )


def _answerer(
    settings: Settings,
    access: RecordAccess,
    catalog: EntitlementCatalog,
    provider: ModelProvider,
    models: ModelRegistry,
) -> GroundedAnswerer:
    index = build_index(settings)
    retriever = HybridPolicyRetriever(
        directory=DirectoryThroughAccess(access),  # safe from any thread
        catalog=catalog,
        embedder=index.embedder,
        store=index.store,
        keyword_index=index.keyword_index,
        reranker=_reranker(settings),
        profiles=load_profiles(settings.retrieval_config),
        corpus_fingerprint=index.fingerprint,
    )
    role = models.resolve("conversation")
    return GroundedAnswerer(
        retriever=retriever,
        provider=provider,
        call=role.call,
        prices=role.model.prices,
        template=load_template(settings.prompts_dir, EVIDENCE_TEMPLATE_ID),
    )


def open_ledger(path: Path) -> DecisionLedger:
    """The SQLite ledger in the database at ``path`` (for ``scripts/verify_ledger.py``)."""
    return SqliteDecisionLedger(path)


def _vector_store(settings: Settings) -> VectorStore:
    if settings.vector_store == "memory":
        return InMemoryVectorStore()
    from kestrel.adapters.chroma.vector_store import persistent_store

    return persistent_store(settings.chroma_dir, CHROMA_COLLECTION)


def _embedder(settings: Settings) -> Embedder:
    if settings.retrieval_models == "fake":
        return HashingEmbedder()
    from kestrel.adapters.sentence_transformers.embedder import SentenceTransformerEmbedder

    models = load_models(settings.retrieval_config)
    return SentenceTransformerEmbedder(models.embedder, models.query_prefix)


def _reranker(settings: Settings) -> Reranker:
    if settings.retrieval_models == "fake":
        return OverlapReranker()
    from kestrel.adapters.cross_encoder.reranker import CrossEncoderReranker

    return CrossEncoderReranker(load_models(settings.retrieval_config).reranker)
