# 0037. Show each run's steps in the app's Activity panel, and remove Phoenix

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-28
- **Milestone:** M6 (MVP)
- **Supersedes:** [0003](0003-phoenix-and-trace-conventions.md) (Phoenix as the trace
  viewer; the OpenInference attribute names stay) and
  [0006](0006-phoenix-default-ports.md)

## Context

The owner asked for the agent's tool traces to show inside the Streamlit app, in a side
panel "just like how Claude has", and for Phoenix to be removed from the project
completely. Two choices were put to the owner, and the owner picked both recommended
options:

- **Placement.** A right-hand Activity column on the Assistant page, live while a
  decision runs. My requests and the Review queue get a "Show steps" toggle on each card.
- **Detail.** Inputs and outputs, never prompts. That means:
  - each tool's name, arguments and result
  - passages and their scores
  - each model call's model, tokens, cost and time
  - the policy gate's rules and final decision
  - never the prompt, the system text or the model's thoughts
  - a sensitive turn shows only "Handed off privately"

This reverses two things:

- CLAUDE.md's rule "never build a custom dashboard or trace viewer (Phoenix is the
  viewer)".
- The brief's call for a local Arize Phoenix (sections 2 and 7).

The owner's request overrides both. `PROJECT_BRIEF.md` is left unchanged, as the
requirements source, and this ADR records the deviation.

Verified this session:

- Spans already carry `session.id` (the conversation) and `kestrel.request_number`
  (`CorrelationSpanProcessor`), so a store can find a conversation's or a request's
  traces without a new ID.
- `RedactingSpanExporter` already strips content from spans made inside
  `sensitive_content()`.
- The UI polls the read routes every few seconds. Stored as they are, those polls would
  bury the turns.

## Decision

**Spans go to a local trace store, and the API turns them into steps.**

- **The pipeline.** Each process that traces (the API and the worker) calls
  `factory.start_tracing(settings, container.traces)`. The provider sends spans through
  `RedactingSpanExporter` → `StoringSpanExporter` → `TraceStore`.
  - The export batch runs every 500 ms (`EXPORT_DELAY_MS`), so a running decision
    shows up within about a second.
  - Tests use a `SimpleSpanProcessor`.
- **The store.**
  - The `TraceStore` port (`ports/traces.py`) has `add`, `for_conversation` and
    `for_request`. Each lookup returns every span of each matching trace.
  - `SqliteTraceStore` writes `.data/traces.db` (WAL, a connection per call).
  - `InMemoryTraceStore` backs memory records and tests, and passes the same contract
    suite.
- **What is never stored:**
  - the MCP SDK's transport spans and the record reads (the `mcp.call` span already has
    the tool's arguments and result)
  - any span started inside `not_stored()`, which wraps the polled read routes
  - any `llm.input_messages`, `llm.output_messages`, `llm.prompts` or `llm.system`
    attribute, whoever set it
- **The presenter.** `domain/activity.py` is pure Python. `present(spans, private=…)`
  turns spans into runs: Turn, Submit, Request form, Action, Review and Decision run.
  - It reads an allow-list of attributes for each step kind: route, tool, retrieval,
    model, answer, gate, wait and private.
  - A decision run whose root hasn't ended yet shows as "running".
  - A private run is shown as one step, "Handed off privately". A run is private when:
    - its router span was sensitive
    - it ran the guarded hand-off
    - its request is sensitive
- **New spans.**
  - `model.call`: every model call outside ReAct, through `telemetry/llm.traced_complete`,
    with its tokens, cache use and cost.
  - `policy_gate`: the gate's proposed, engine and final outcomes, its rules and its
    clauses.
- **The routes.** Each one returns `{runs: [...]}`:
  - `GET /v1/conversations/{id}/activity`: the conversation's runs, plus each of the
    employee's own requests' decision runs.
  - `GET /v1/conversations/{id}/requests/{number}/activity`: 404 unless it is the
    employee's own request.
  - `GET /v1/reviewer-sessions/{id}/requests/{number}/activity`: an active reviewer, and
    only for a request on the review queue.
- **The UI.** `app/components/activity.py` shows runs newest first, one expander each.
  Every payload string goes through `st.text` or `st.code`, never Markdown.
- **Phoenix is gone.** The following are removed:
  - the Phoenix process in `make up`, and Phoenix data from `make reset`
  - the `phoenix_url` setting and `KESTREL_PHOENIX_URL`
  - the trace links on cards, so the card schema goes to `"2"`, with `trace_url`
    removed
  - the UI's own `ui.card` and `ui.action` spans
  - the MCP server's tracing
  - `arize-phoenix-otel`, `openinference-instrumentation` and
    `openinference-instrumentation-anthropic`
- **Kept.** The OpenInference attribute names on spans, and the decision's `trace_id`
  in the ledger.

## Alternatives considered

- **Keep Phoenix and embed it in an iframe.** That still needs a second server, and
  Phoenix shows prompts and messages. The owner asked for Phoenix to be removed.
- **Rebuild the steps from graph state or the ledger.** These hold decisions, not
  the tool calls, passages, tokens or timing of each step. Spans already have all of
  that.
- **Read the spans from an in-process exporter in the API.** The worker runs decisions
  in another process, so its spans would never reach the API.
- **Store raw spans and filter in the UI.** Then the UI would decide what is safe to
  show. The domain presenter decides, behind the API's ownership checks.

## Consequences

- The Activity panel shows the same steps the agent took, with no second tool to run.
  `make up` starts four processes, not five.
- **Nothing prunes the trace store.** `.data/traces.db` grows with use. `make reset`
  deletes it. Add pruning if it matters.
- An old `.data/phoenix` folder belongs to the owner. `make reset` never deletes it.
- The submission run (`run_four_requests.py`) saves each request's steps as `activity`,
  and the PDF shows them as tables. Runs recorded before this change show a note
  instead.
- A card with `card_schema_version` "1" still renders, and its trace link is shown as
  plain text, never as a link.
- Revisit if the project needs cross-process trace search, metrics or evaluation views.
  A trace server would earn its place then.
