# 0011. Ports and adapters, with one composition root chosen by settings

- **Status:** Accepted
- **Date:** 2026-11-27
- **Milestone:** M2

## Context

Brief section 4.3 asks for a hexagonal design that extends Week 6's ports. It lists the
domain core, eleven ports and six adapter families. CLAUDE.md adds three rules: the domain
never imports adapters, `factory.py` is the only composition root, and the Foundry key is
read only where the model client is built.

## Decision

**Ports (`src/kestrel/ports/`)** are `typing.Protocol`s marked `runtime_checkable`. Each
has one contract suite in `tests/contract/` that every adapter of it must pass unchanged.

| Port | Adapters | Since |
|---|---|---|
| `EmployeeDirectory`, `AssetInventory` | `memory`, `sqlite` | M2 |
| `EntitlementCatalog` | `files` (YAML; re-read when the file's hash changes), `memory` | M2 |
| `TicketingSystem` (idempotent create; status, decision, work notes, assignment) | `memory`, `sqlite` | M2 |
| `Clock` | `SystemClock`, `FixedClock` | M2 |
| `ModelProvider` | `foundry` (Claude through `AnthropicFoundry`), `fake` (scripted, with simulated prompt caching) | M2 |
| `PolicyRetriever` | `HybridPolicyRetriever` over the ports below | M2 |
| `Embedder` | `sentence_transformers`, `fake` (hashing) | M2 |
| `VectorStore` | `chroma` (in-process `PersistentClient`), `memory` | M2 |
| `KeywordIndex` | `keyword` (term overlap plus a section-ID boost) | M2 |
| `Reranker` | `cross_encoder`, `fake` (word overlap) | M2 |

**Deferred, with the milestone that needs them:**

- `ConversationChannel`, `RequestRouter` and `Pipeline` come in M4, with their first
  implementations: the Conversation API, the rules-first router and the first three
  pipelines. Defining them now, with nothing using them, would fix signatures before the
  graph and HITL design settle them.
- `ToolGateway` (the agent's MCP client) comes in M3.
- `DeviceHealth` is optional in the brief. It isn't planned: fault history comes from the
  asset register.

**Composition root.** `kestrel.factory.build_container(settings, environ=...)` wires every
port. `Settings.from_env` reads `KESTREL_*` variables and validates them:

| Variable | Values |
|---|---|
| `KESTREL_ENV` | `local`, `test` or `eval` |
| `KESTREL_LLM_PROVIDER` | `foundry` or `fake` |
| `KESTREL_RECORDS` | `sqlite` or `memory` |
| `KESTREL_VECTOR_STORE` | `chroma` or `memory` |
| `KESTREL_RETRIEVAL_MODELS` | `local` or `fake` |
| `KESTREL_AS_OF` | a fixed "today" |
| `KESTREL_DATA_DIR` | default `.data/` |
| `KESTREL_PHOENIX_URL` | the Phoenix URL |

Settings never hold credentials. The factory reads `ANTHROPIC_FOUNDRY_API_KEY` and
`ANTHROPIC_FOUNDRY_RESOURCE` from the environment it's given, passes them straight to the
SDK client, and names a missing variable without echoing any value. SQLite is seeded on
first start only, so restarts keep requests (`make reset`, M6, reseeds). The policy index
syncs incrementally on every start (ADR 0010); `scripts/reindex.py` runs that sync on its
own.

**Enforced by tests (`tests/unit/test_architecture.py`):**

- The domain imports only the standard library and `kestrel.domain`.
- No module outside `kestrel/adapters/` and `factory.py` imports an adapter.
- `anthropic`, `chromadb`, `sentence_transformers` and `torch` are imported only inside
  adapters. Heavy adapters are imported only when selected, so the offline stack starts
  without torch.

## Alternatives considered

- **A dependency-injection framework:** about 15 objects don't need one, and a plain
  function is easier to read and to test.
- **Defining every brief port now:** see "Deferred" above.
- **Reading credentials into settings, as Week 6 did:** that puts the key into an object
  that gets logged, printed in tracebacks, and passed around.

## Consequences

- Swapping a system of record or a model means a new adapter that passes the port's
  contract suite, plus one branch in `factory.py`. Nothing else changes.
- The default settings are the real stack (Foundry, SQLite, Chroma, local models). Tests
  and the offline demo set the fake and memory options explicitly.
- **Resolved by ADR 0013 (2026-11-27):** the demo pins `KESTREL_AS_OF=2026-11-27`, and
  evaluation runs fail unless it matches the dataset. The original question was the demo clock. The seed data and the golden set
  are as of 2026-11-27, and asset ages and refresh dates are computed from "today". With
  the system clock, outcomes drift as real days pass. `KESTREL_AS_OF=2026-11-27` pins
  them, and evaluation runs must set it.
