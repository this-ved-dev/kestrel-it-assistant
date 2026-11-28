# Kestrel IT Equipment Assistant (local edition)

An IT equipment assistant for Kestrel Analytics, a fictional 1,400-person firm. Employees chat
with it in a local Streamlit app. It answers policy questions with citations, captures
equipment requests, and approves, denies or escalates them to a human reviewer. It decides
only when policy is unambiguous. Every decision cites a policy clause and has a complete
OpenTelemetry trace in a local Arize Phoenix.

> **Status: M4 (orchestration and the Conversation API).** So far:
>
> - the domain core, the deterministic policy engine and the policy gate
> - the Equipment Standard, the structured entitlements, the seeded dataset and the frozen
>   golden set
> - Week 6 retrieval with an enforced access filter, and evidence-checked answers
> - the MCP server with role-scoped local tokens (15 tools, Inspector-checked)
> - the router (rules, then a classifier), and the grounded-answer, lookup, rules-first
>   and guarded hand-off pipelines
> - the conversation and decision graphs (LangGraph, SQLite checkpoints), with reviewer
>   sign-off and resume
> - the work queue, the safety net and the hash-chained decision ledger
> - the Conversation API (FastAPI) with versioned cards
>
> Reference conversations 1, 2, 3 and 6 pass offline through the API. The remaining
> pipelines come in M5 and the Streamlit app in M6. See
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
| `src/kestrel/orchestration/` | Router, pipelines, the conversation and decision graphs (ADR 0019) |
| `src/kestrel/api/` | The Conversation API, client tokens and cards (ADRs 0020–0022) |
| `src/kestrel/worker/` | The queue worker and the safety net (ADR 0018) |
| `src/kestrel/factory.py` | The composition root (ADR 0011) |
| `config/` | Model registry, retrieval profiles, and orchestration thresholds and flags (`app.yaml`) |
| `policy/` | The Equipment Standard (Markdown) and `entitlements.yaml` (source of truth, ADR 0008) |
| `prompts/` | Versioned prompt templates |
| `eval/golden/` | The frozen golden set |

Commands, conventions and test markers are in [CLAUDE.md](CLAUDE.md). The requirements are
in [PROJECT_BRIEF.md](PROJECT_BRIEF.md).
