# Kestrel IT Equipment Assistant (local edition)

An IT equipment assistant for Kestrel Analytics, a fictional 1,400-person firm. Employees chat
with it in a local Streamlit app. It answers policy questions with citations, captures
equipment requests, and approves, denies or escalates them to a human reviewer. It decides
only when policy is unambiguous. Every decision cites a policy clause and has a complete
OpenTelemetry trace in a local Arize Phoenix.

> **Status: M2 (ports and retrieval).** So far:
>
> - the domain core and the deterministic policy engine
> - the Equipment Standard and the structured entitlements, with a drift test between them
> - the seeded dataset and the frozen golden set (261 cases)
> - every M2 port, with memory and SQLite systems of record
> - a cache-aware prompt builder, the model registry, and the Foundry and fake model providers
> - Week 6 retrieval, adapted with an enforced access filter, incremental indexing,
>   profiles and the no-answer rule
>
> The MCP server, the orchestration graph, the pipelines and the app come in M3–M6. See
> [`docs/adr/`](docs/adr/README.md) for every decision.

## Quick start

```bash
uv sync
cp .env.example .env               # fill in ANTHROPIC_FOUNDRY_API_KEY and ANTHROPIC_FOUNDRY_RESOURCE
uv run pytest -m "not integration and not foundry"   # offline: fake model, in-memory spans
uv run pytest -m integration       # real local embedding and rerank models (HF cache)
uv run python scripts/reindex.py   # build or sync the policy index in .data/chroma
KESTREL_AS_OF=2026-11-27 uv run python scripts/answerability_eval.py   # offline (ADRs 0012, 0013)
uv run python scripts/keys.py      # generate the MCP signing key into .env (never printed)
uv run python -m kestrel.mcp_server   # MCP server on http://127.0.0.1:8765/mcp (ADR 0016)
uv run python scripts/inspector_check.py   # MCP Inspector CLI checks (needs Node)
```

Offline with no keys: set `KESTREL_LLM_PROVIDER=fake` (and `KESTREL_RETRIEVAL_MODELS=fake`
to skip the local models too).

## Layout

| Path | What |
|---|---|
| `src/kestrel/domain/` | Pure domain: models, policy engine, prompt layout, retrieval types, access filter |
| `src/kestrel/ports/` | Protocols for every swappable dependency |
| `src/kestrel/adapters/` | memory, sqlite, files, chroma, keyword, sentence_transformers, cross_encoder, foundry, fake, mcp_client |
| `src/kestrel/retrieval/` | Corpus loading, chunking, incremental indexing, the retriever, grounded answers |
| `src/kestrel/mcp_server/` | The MCP server: tools, schemas, local token auth (ADR 0016) |
| `src/kestrel/factory.py` | The composition root (ADR 0011) |
| `config/` | Model registry and retrieval profiles |
| `policy/` | The Equipment Standard (Markdown) and `entitlements.yaml` (source of truth, ADR 0008) |
| `prompts/` | Versioned prompt templates |
| `eval/golden/` | The frozen golden set |

Commands, conventions and test markers are in [CLAUDE.md](CLAUDE.md). The requirements are
in [PROJECT_BRIEF.md](PROJECT_BRIEF.md).
