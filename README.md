# Kestrel IT Equipment Assistant (local edition)

An IT equipment assistant for Kestrel Analytics, a fictional 1,400-person firm. Employees chat
with it in a local Streamlit app. It answers policy questions with citations, captures
equipment requests, and approves, denies or escalates them to a human reviewer. It decides
only when policy is unambiguous. Every decision cites a policy clause. Every step it takes
(tools and their results, passages, model calls with tokens and cost, the policy gate) shows
in the app's Activity panel, built from its OpenTelemetry spans ([ADR 0037](docs/adr/0037-activity-panel-replaces-phoenix.md)).

> **Status: MVP for the client demo ([ADR 0035](docs/adr/0035-mvp-scope-for-the-client-demo.md)).**
> The goal is the brief's six reference conversations, live through the Streamlit app and
> with their steps in the Activity panel, plus the Week 7 rubric (an MCP server with four tools, ReAct with
> reflection, approve/deny/escalate, CI). Plan-and-execute, decompose-and-route, the offline
> experiments (M7), cassettes and the M8 hardening documents are out of scope. Work on
> those is being removed. See [`docs/adr/`](docs/adr/README.md) for every decision.

## Demo

The client demo is the six reference conversations, live: `make up`, then follow
[`docs/runbooks/demo.md`](docs/runbooks/demo.md). Check them beforehand with
`uv run python scripts/demo_check.py` (estimate), then add `--confirm-paid` (about $0.10).

## Quick start

```bash
uv sync
cp .env.example .env               # fill in ANTHROPIC_FOUNDRY_API_KEY and ANTHROPIC_FOUNDRY_RESOURCE
uv run pytest -m "not integration and not foundry"   # offline: fake model, in-memory spans
uv run pytest -m integration       # real local embedding and rerank models (HF cache)
uv run python scripts/reindex.py   # build or sync the policy index in .data/chroma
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
| `src/kestrel/worker/` | The queue worker (ADR 0018) |
| `src/kestrel/factory.py` | The composition root (ADR 0011) |
| `config/` | Model registry, retrieval profiles, and orchestration thresholds and flags (`app.yaml`) |
| `policy/` | The Equipment Standard (Markdown) and `entitlements.yaml` (source of truth, ADR 0008) |
| `prompts/` | Versioned prompt templates |
| `eval/golden/` | The frozen golden set |

Commands, conventions and test markers are in [CLAUDE.md](CLAUDE.md). The requirements are
in [PROJECT_BRIEF.md](PROJECT_BRIEF.md).
