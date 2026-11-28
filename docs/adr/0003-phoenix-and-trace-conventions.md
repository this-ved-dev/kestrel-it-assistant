# 0003. Run Phoenix 22.1.0 locally with uvx and trace with OpenInference conventions

- **Status:** Superseded by [0037](0037-activity-panel-replaces-phoenix.md) (the OpenInference
  attribute names stay); gRPC port superseded earlier by [0006](0006-phoenix-default-ports.md)
- **Date:** 2026-11-27
- **Milestone:** M0

## Context

The brief (sections 2 and 7) requires OpenTelemetry for every agent action, exported to a
local Arize Phoenix, using the semantic conventions Phoenix renders, verified first. Tests
must not need Phoenix, and the app must start with a warning when Phoenix is down.

**Read in current Phoenix and OpenInference docs and source (2026-11-27):**

- `arize-phoenix` 22.1.0 runs with `phoenix serve`. The UI and OTLP/HTTP (`/v1/traces`) are
  on port 6006 and OTLP/gRPC on 4317 by default, configurable with `PHOENIX_PORT` and
  `PHOENIX_GRPC_PORT`.
- Data lives in `PHOENIX_WORKING_DIR`. Without a database URL, the source defaults to
  `sqlite:///{working_dir}/phoenix.db`; the configuration page says "a temporary folder".
  The run below settled it.
- Since 21.0.0, auth follows the bind address. With `PHOENIX_HOST=127.0.0.1` it is off. The
  Docker image binds `::`, so auth is on there.
- The UI renders OpenInference attributes natively. Since 15.10 it converts `gen_ai.*`
  attributes on ingest, but only to fill gaps.
- There is a stable deep link, `/redirects/traces/{otel_trace_id}`.
- `openinference-instrumentation-anthropic` 3.3.9 instruments `messages.create` and
  `stream`. Its test suite builds `AnthropicFoundry`.
- `openinference-instrumentation-langchain` covers LangGraph through the LangChain callback
  handler.

**Verified by running it here:**

- **Startup and storage.** `uvx --from arize-phoenix==22.1.0 phoenix serve` with
  `PHOENIX_WORKING_DIR=.data/phoenix` reported
  `sqlite:////…/Week7/.data/phoenix/phoenix.db` and served on `127.0.0.1:6006`.
- **Port clash.** The default gRPC port 4317 was already taken. The previous attempt's
  local Docker OpenTelemetry collector (`itreq-dev-otel-collector-1`) holds 4317 and 4318,
  so Phoenix failed to start until `PHOENIX_GRPC_PORT=4327` was set.
- **Correlation IDs.** A span sent with our provider arrived in project `kestrel-local`
  with `session.id`, the `kestrel.*` attributes and `kestrel.env`. Phoenix split the
  `metadata` JSON into `metadata.<key>` attributes.
- **LLM spans.** Through `AnthropicFoundry`, the Anthropic instrumentor produced
  `messages.create` spans as children of our span. They carried `llm.provider = azure`,
  `llm.model_name = claude-sonnet-5-5`, `llm.token_count.prompt`, `.completion` and
  `.total`, and `llm.token_count.prompt_details.cache_write` and `.cache_read`.
  `llm.token_count.prompt` *includes* cached tokens (3043 = 13 uncached + 3030 cached).
- **Phoenix down.** Creating a span still took about 0.1 ms. The batch exporter logged
  retries and then dropped the batch. Only `force_flush` at shutdown waited, about 6.9 s.
- **Deep link.** `GET /redirects/traces/<id>` returns HTTP 200 with no server-side
  redirect. **Unverified:** that it lands on the trace page in a browser; to be checked in
  M6.

**Not verified:**

- Whether Phoenix's built-in cost table prices `claude-sonnet-5-5` with provider `azure`.
- Whether Phoenix accepts cost attributes we send ourselves.

## Decision

- **Run Phoenix with `uvx --from arize-phoenix==22.1.0 phoenix serve`.** This pins the
  version but keeps Phoenix's large dependency tree out of our `uv.lock`. Settings:
  - `PHOENIX_HOST=127.0.0.1`, so auth stays off on loopback
  - `PHOENIX_PORT=6006`
  - `PHOENIX_GRPC_PORT=4327`
  - `PHOENIX_WORKING_DIR=.data/phoenix` (gitignored)
- **Use OpenInference conventions:**
  - `session.id` is the conversation ID, so a conversation groups in the Sessions view.
  - `user.id` is the pseudonymised employee ID.
  - `metadata` (JSON) plus flat `kestrel.*` copies carry the request number, request type,
    pipeline, thread and run.
  - `kestrel.env` is on every span.
- **Stamp correlation IDs in one place.** A `CorrelationSpanProcessor` stamps them from
  context, so auto-instrumented spans carry them too
  (`src/kestrel/telemetry/setup.py`).
- **Export in batches over OTLP/HTTP.** A Phoenix that is down never slows a request.
  Startup calls `phoenix_is_reachable()` and shows a warning instead of failing.
- **Use maintained auto-instrumentation** for the Anthropic SDK (and for LangGraph from
  M4), and manual spans for everything else.
- **Our own cost figure is authoritative:** tokens × prices in config, on a
  `kestrel.cost_usd` attribute and in the decision ledger. Phoenix's UI cost is a
  convenience.
- **Tests use `InMemorySpanExporter`** through `build_tracer_provider(exporter=…)`.

## Alternatives considered

- **Phoenix as a project dependency:** pulls hundreds of packages (FastAPI, SQLAlchemy,
  pydantic-ai, botocore and more) into our lockfile and risks conflicts with Streamlit, MCP
  and LangGraph.
- **Docker image:** optional per the brief. It turns auth on by default and adds nothing
  locally.
- **OpenTelemetry GenAI (`gen_ai.*`) conventions:** Phoenix only converts these to fill
  gaps. OpenInference is what the UI natively understands and what the instrumentors emit.
- **`phoenix.otel.register()`:** it builds the same SDK provider. We build it ourselves so
  that tests and production share one code path, with the correlation processor always
  installed.

## Consequences

- `make up` (M6) must set `PHOENIX_GRPC_PORT=4327` and check that the ports are free.
- Stopping the app with Phoenix down can wait several seconds while the exporter flushes. If
  that bothers us, lower the exporter timeout.
- Backup: stop Phoenix, then copy `.data/phoenix`. Reset: delete it. The runbook lands in
  M8.
- Revisit if Phoenix changes its default ports or auth behaviour.
