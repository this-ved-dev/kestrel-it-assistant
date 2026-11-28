# 0001. Scope and architecture: two processes, four tools, one service

- Status: accepted
- Date: 2026-11-28

## Context

The Week 7 lab asks for an MCP server with four tools, a ReAct agent with reflection that
uses them, four demo requests, unit tests and a CI pipeline. An earlier version of this
repository had grown well past that: a FastAPI conversation API, LangGraph graphs, a
worker and queue, a request router, UI cards, OpenTelemetry tracing and fifteen more MCP
tools. Each part worked, but together they hid the lab's core, and most of the tests
guarded code the lab doesn't need. Those were removed, and their 38 ADRs with them (they
remain in git history).

## Decision

Two processes, each with one job:

```text
Streamlit (4 pages) -> Service (in process) -> intake guard (rules, then Haiku)
                                            -> DecisionAgent --MCP over HTTP--> MCP server (4 tools)
                                            -> conclude: the policy gate decides
                                            -> RunStore: status, steps and ledger row in one transaction
                                            -> GroundedAnswerer (Ask policy)
```

- **The app** (`app/`, Streamlit) calls only `kestrel.service.Service`, built once per
  process by `factory.build_app_service`. The pages are Request, My requests, Review and
  Ask policy. Text from records goes through `st.text`, never Markdown.
- **The MCP server** (`python -m kestrel.mcp_server`) serves the four tools (ADR 0002). It
  builds no model and no index, so it never holds the Foundry key.
- **Ports and adapters.** `src/kestrel/domain/` is pure Python. Only `factory.py` imports
  adapters, and client libraries (`anthropic`, `chromadb`, `sentence_transformers`,
  `torch`) appear only inside adapters. The agent reaches records only through MCP: it
  never imports the record, run or ledger ports, the MCP server or `sqlite3`.
  `tests/unit/test_architecture.py` enforces each rule, and also keeps FastAPI, LangGraph
  and OpenTelemetry out.
- **Fail fast.** `factory.check_configuration` reads every file and credential the app
  needs, writes nothing and calls no model. `build_app_service` runs it before touching
  the database; `python -m kestrel.check` runs it for an operator. An employee sees one
  generic line, and the reason goes to the log.
- **Logs** are JSON lines with allow-listed fields only (`kestrel.logs`), so free text
  can't be logged by accident.
- **Running it.** Locally, `make up` starts both processes on 127.0.0.1 (`scripts/dev.py`),
  and offline mode (`KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake`) needs no
  network. In containers, `compose.yaml` runs one image as two containers. The app joins
  the MCP container's network namespace, so both still talk over 127.0.0.1 and only the
  UI port is published, on the host's loopback. Only the app container gets the Foundry
  key. Both run read-only as a non-root user, with every capability dropped.

## Consequences

- One Python process serves the UI and runs the agent, so a long run holds a Streamlit
  session. That suits a lab with a handful of users. A larger deployment would move the
  run behind a queue, as the removed worker did.
- Policy Q&A stays (ADR 0007), so torch and two local models remain dependencies. The
  image is large (about 2 GB of Python packages, mostly torch).
- The Streamlit app is the only front end. There is no public API to version.
