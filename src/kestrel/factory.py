"""The composition root: the only module that picks and wires adapters.

Everything else depends on ports. Settings choose the adapters, and YAML under ``config/``
supplies the model registry, the app limits and the retrieval profiles.

Two processes are wired here:

- :func:`build_equipment_functions`, for the MCP server: the four tools over SQLite. No
  model and no vector index, so that process never holds the Foundry key.
- :func:`build_app_service`, for Streamlit: intake, the agent (which reaches the tools only
  over MCP), the policy gate, the run store and policy answers.

Credentials are read from the environment only here: the Foundry key in
:func:`build_model_provider` and the MCP signing key in :func:`_signing_key`. Heavy clients
(torch, Chroma, the Anthropic SDK) are imported only when selected, so the offline stack
starts without them.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import yaml

from kestrel.adapters.clock import FixedClock, SystemClock
from kestrel.adapters.fake.model import FakeModel
from kestrel.adapters.fake.retrieval import HashingEmbedder, OverlapReranker
from kestrel.adapters.files.entitlements import YamlEntitlementCatalog
from kestrel.adapters.keyword.substring import SubstringKeywordIndex
from kestrel.adapters.memory.vector_store import InMemoryVectorStore
from kestrel.adapters.sqlite.access import SqliteRecordAccess
from kestrel.adapters.sqlite.ledger import SqliteDecisionLedger
from kestrel.adapters.sqlite.records import connect, initialise_database
from kestrel.adapters.sqlite.runs import SqliteRunStore
from kestrel.adapters.views import DirectoryThroughAccess
from kestrel.app_config import DEFAULT_AGENT, AgentSettings, load_app_config
from kestrel.config import Settings
from kestrel.data.dataset import load_dataset
from kestrel.errors import ConfigurationError
from kestrel.model_registry import ModelRegistry
from kestrel.ports.clock import Clock
from kestrel.ports.ledger import DecisionLedger
from kestrel.ports.models import ModelProvider
from kestrel.ports.records import EntitlementCatalog, RecordAccess
from kestrel.ports.retrieval import Embedder, KeywordIndex, Reranker, VectorStore
from kestrel.prompting import load_template
from kestrel.retrieval.answering import GroundedAnswerer
from kestrel.retrieval.corpus import corpus_fingerprint, load_documents, quarantine_superseded
from kestrel.retrieval.generation import EVIDENCE_TEMPLATE_ID
from kestrel.retrieval.indexing import IndexReport, sync_index
from kestrel.retrieval.profiles import load_models, load_profiles
from kestrel.retrieval.retriever import HybridPolicyRetriever

if TYPE_CHECKING:
    from kestrel.mcp_server.auth import JwtTokenVerifier
    from kestrel.mcp_server.functions import EquipmentFunctions
    from kestrel.service import Service

KEY_VARIABLE = "ANTHROPIC_FOUNDRY_API_KEY"
RESOURCE_VARIABLE = "ANTHROPIC_FOUNDRY_RESOURCE"
CHROMA_COLLECTION = "kestrel-policy"
DEMO_TIME = time(9, 0, tzinfo=UTC)
LOOPBACK = "127.0.0.1"
ANSWER_ROLE = "answerer"


@dataclass(frozen=True)
class PolicyIndex:
    """The synced policy index."""

    store: VectorStore
    keyword_index: KeywordIndex
    embedder: Embedder
    report: IndexReport
    quarantined: tuple[str, ...]
    fingerprint: str


# --- the two processes --------------------------------------------------------------------


def build_equipment_functions(settings: Settings) -> EquipmentFunctions:
    """The four tools over the local database, for the MCP server's process.

    It builds no model and no vector index: the tools need neither. A new database is
    created and seeded once.

    Raises:
        ConfigurationError: Unless records are in SQLite (the tools and the app share one
            database).
    """
    from kestrel.mcp_server.functions import EquipmentFunctions

    clock = build_clock(settings)
    prepare_database(settings)
    return EquipmentFunctions(
        SqliteRecordAccess(settings.database_path, clock),
        SqliteRunStore(settings.database_path, clock),
        YamlEntitlementCatalog(settings.policy_dir / "entitlements.yaml"),
        clock,
    )


def build_app_service(settings: Settings, *, environ: Mapping[str, str], mcp_url: str) -> Service:
    """The application service for the Streamlit process.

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

    check_configuration(settings, environ)
    prepare_database(settings)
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


# --- shared pieces ------------------------------------------------------------------------

APP_ROLES = ("intake", "decider", "critic", ANSWER_ROLE)


def check_configuration(settings: Settings, environ: Mapping[str, str]) -> None:
    """Read every file and credential the app needs, and write nothing.

    The app runs this before it touches the database, so a broken file or a missing key
    stops it at start-up with one message, not on an employee's first request. Messages
    name the file or variable, never a credential's value. No model or network call.

    Raises:
        ConfigurationError: The first problem found.
    """
    from kestrel.agent.intake import INTAKE_TEMPLATE_ID
    from kestrel.agent.loop import AGENT_TEMPLATE_ID, CRITIC_TEMPLATE_ID

    def step[T](label: str, load: Callable[[], T]) -> T:
        try:
            return load()
        except ConfigurationError as exc:
            raise ConfigurationError(f"{label}: {exc}") from exc
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            raise ConfigurationError(f"{label}: {type(exc).__name__}: {exc}") from exc

    app = step("config/app.yaml", lambda: load_app_config(settings.app_config))
    models = step("config/models.yaml", lambda: ModelRegistry.from_yaml(settings.models_config))
    for role in APP_ROLES:
        step(f"config/models.yaml role {role}", functools.partial(models.resolve, role))
    for template in (
        INTAKE_TEMPLATE_ID,
        AGENT_TEMPLATE_ID,
        CRITIC_TEMPLATE_ID,
        EVIDENCE_TEMPLATE_ID,
    ):
        step(f"prompt {template}", functools.partial(load_template, settings.prompts_dir, template))
    step(
        "policy/entitlements.yaml",
        lambda: YamlEntitlementCatalog(settings.policy_dir / "entitlements.yaml").entitlements(),
    )
    step("policy documents", lambda: load_documents(settings.policy_dir))
    step("config/retrieval_profiles.yaml", lambda: load_profiles(settings.retrieval_config))
    step("config/retrieval_profiles.yaml", lambda: load_models(settings.retrieval_config))
    step("data/seed", lambda: load_dataset(settings.seed_dir))
    step("MCP signing key", lambda: _signing_key(environ))
    step("model provider", lambda: build_model_provider(settings, environ, app.agent))


def prepare_database(settings: Settings) -> Path:
    """Create and seed the SQLite database if it is new; returns its path."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with closing(connect(settings.database_path)) as conn:
        initialise_database(conn, lambda: load_dataset(settings.seed_dir))
    return settings.database_path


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


def loopback_url(url: str) -> str:
    """``url`` if it is plain HTTP on 127.0.0.1, the only place our servers listen.

    The app signs a token for every tool call, so the MCP URL must not lead off this machine.

    Raises:
        ConfigurationError: For any other scheme or host.
    """
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != LOOPBACK or parsed.username:
        raise ConfigurationError(f"must be an http://{LOOPBACK}:<port>/... URL, not {url!r}")
    return url


def build_token_verifier(environ: Mapping[str, str]) -> JwtTokenVerifier:
    """The MCP server's token verifier, with the signing key read from ``environ`` here only."""
    from kestrel.mcp_server.auth import JwtTokenVerifier

    return JwtTokenVerifier(_signing_key(environ))


def build_token_issuer(environ: Mapping[str, str]) -> Callable[..., str]:
    """Issues local tokens (keyword arguments of :func:`~kestrel.mcp_server.auth.issue_token`)."""
    from kestrel.mcp_server.auth import issue_token

    return functools.partial(issue_token, _signing_key(environ))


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


def open_ledger(path: Path) -> DecisionLedger:
    """The SQLite ledger in the database at ``path`` (for ``scripts/verify_ledger.py``)."""
    return SqliteDecisionLedger(path)


# --- private helpers ----------------------------------------------------------------------


def _signing_key(environ: Mapping[str, str]) -> bytes:
    from kestrel.mcp_server.auth import KEY_VARIABLE as name
    from kestrel.mcp_server.auth import decode_signing_key

    value = environ.get(name)
    if not value:
        raise ConfigurationError(
            f"{name} not set; run `uv run python scripts/keys.py` to generate it"
        )
    return decode_signing_key(value)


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
    )
    role = models.resolve(ANSWER_ROLE)
    return GroundedAnswerer(
        retriever=retriever,
        provider=provider,
        call=role.call,
        prices=role.model.prices,
        template=load_template(settings.prompts_dir, EVIDENCE_TEMPLATE_ID),
    )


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
    return SentenceTransformerEmbedder(
        models.embedder, models.embedder_revision, models.query_prefix
    )


def _reranker(settings: Settings) -> Reranker:
    if settings.retrieval_models == "fake":
        return OverlapReranker()
    from kestrel.adapters.cross_encoder.reranker import CrossEncoderReranker

    models = load_models(settings.retrieval_config)
    return CrossEncoderReranker(models.reranker, models.reranker_revision)
