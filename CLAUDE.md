# CLAUDE.md

Conventions for working on the Kestrel IT Equipment Assistant. `PROJECT_BRIEF.md` is the
requirements source; `docs/adr/` records every decision since. Keep this file current.

## Scope cut in progress (ADR 0038)

The code is being cut to the brief one pull request at a time. **New code follows the brief.**
Sections below that describe the Conversation API, LangGraph graphs, the worker and queue, the
router, cards, tracing spans, the Activity panel or the 16 request-scoped MCP tools describe
code that still runs but is being removed: don't extend it. Each pull request updates this file
for what it changes; the last one rewrites it and deletes this section.

- MCP tools use the lab's signatures (`employee_id`, `role`, `request`). The agent's code fills
  those arguments, never the model, and the server rejects a value the run's token doesn't name.
- "Show steps" may store and show the model's short `Thought:` line. Prompts, system text and
  thinking blocks are never stored or shown, and a private run stores no steps.
- No employee free text in logs.
- The guard's small-model call never falls back to the large model.
- SQLite: a write that checks before it changes runs inside `write_transaction`
  (`BEGIN IMMEDIATE`). A decision run's writes go through `RunStore` (`ports/runs.py`), never
  `TicketingSystem`; run times and usage limits use the real clock, never `KESTREL_AS_OF`.
  New columns go in `_ADDED_REQUEST_COLUMNS` with a `SCHEMA_VERSION` bump.
- The four tools: plain functions in `mcp_server/functions.py` (unit-tested in `tests/tools/`),
  served by `mcp_server/equipment.py` (`python -m kestrel.mcp_server --lab`). Its process is
  built by `factory.build_equipment_functions`: SQLite only, no model, no index.
- The agent (`src/kestrel/agent/`): `intake.py` (rules, then the `intake` role, `intake.v1`),
  `loop.py` (`DecisionAgent`, `agent.v1` and `agent_critic.v1`), `decide.py` (`conclude`: the
  gate, then a flag by code when the gate escalates). It calls tools only through a
  `RunTools` (`ports/tools.py`; `McpRunTools` over MCP), with a fresh token per call naming
  the run's employee and request. The model's tools take only `item` or `reason`.
- `apply_gate(..., flagged=True)` always escalates (`gate.flagged`, a gate-only reason).
- The agent's limits (steps, revisions, model and tool timeouts, run deadline) live in
  `config/app.yaml` under `agent:`; the Foundry client takes the model timeout and retries.

## Working agreements with the owner

- Say only what you verified (ran it, read it in code, or read current docs this session).
  Mark everything else **unverified**. If a check fails or is skipped, say so.
- Stop at the end of every milestone with a summary: what's done, test results, cost so
  far, open questions. Wait for approval.
- **Ask first** before:
  - creating any cloud resource, or calling any cloud service other than model calls to
    the existing Foundry deployment
  - deploying a model (the owner provisions models)
  - deleting or overwriting anything outside files this project created, including git
    history and other local Docker stacks (such as `medrec-*`)
  - creating a remote or making a first push
  - any evaluation run expected to cost more than $10 in tokens
- **Never:**
  - commit secrets or `.env`
  - disable a failing test to get green
  - let the LLM hold credentials or choose whose data to read
  - show or store a prompt, system text or thinking block, or any step of a private run. The
    model's short `Thought:` line may appear in "Show steps" (ADR 0038)
  - build a dashboard or trace viewer beyond that "Show steps" list

## Git

- Trunk-based, with short-lived branches: `feat/…`, `fix/…`, `chore/…`, `docs/…`.
  Conventional Commits, small commits.
- TDD is visible in history: a `test: … (red)` commit, then `feat: … (green)`.
- No branch protection (ADR 0005). Every change goes through a PR; merge your own PR only
  when CI is green, with a **rebase merge** (never squash).
- End commit messages with the `Co-Authored-By` and `Claude-Session` lines the harness
  provides.

## Commands

```bash
uv sync                                          # install (Python 3.12, locked deps)
uv run pytest -m "not integration and not foundry"   # what CI runs; no network
uv run pytest -m integration                     # real embedding/rerank models (downloads once)
uv run pre-commit run --all-files                # ruff, mypy, gitleaks, yamllint, markdownlint
uv run python scripts/reindex.py                 # sync the policy index (incremental)
uv run python scripts/model_smoke.py --role router   # estimate; add --confirm-paid to send (~$0.01)
make up                                          # whole local stack on 127.0.0.1, prints URLs (ADR 0030)
make status                                      # each process: running, stopped or "port in use, not ours"
make down                                        # SIGTERM only pids in .data/run/ still ours; ARGS=--force adds SIGKILL
make reset                                       # lists what it deletes, then asks; ARGS=--yes; never .data/kev
uv run python -m kestrel.mcp_server              # MCP server, 127.0.0.1:8765/mcp (ADR 0016)
uv run python -m kestrel.api                     # Conversation API, 127.0.0.1:8766 (--host accepts only 127.0.0.1)
uv run python -m kestrel.worker                  # decision worker; SIGTERM finishes the current job
uv run streamlit run app/streamlit_app.py --server.address 127.0.0.1   # UI on 8501 (API at KESTREL_API_URL)
uv run python scripts/mcp_token.py --role Tools.Read  # a 15-minute local token
uv run python scripts/inspector_check.py         # Inspector CLI checks, free, needs Node (CI runs it)
uv run python scripts/verify_ledger.py           # check the decision ledger's hash chain (ADR 0017)
uv run python scripts/submission/one_tool_check.py     # minimal one-tool MCP server + client, free
uv run python scripts/submission/run_four_requests.py  # the 4 test requests; --confirm-paid (~$0.12, ask first)
uv run --with playwright==1.58.0 --with pypdf python scripts/submission/build_pdf.py  # submission PDF (docs/runbooks/submission-pdf.md)
```

Offline, free and deterministic: `KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake`.
Clock (ADR 0013): the demo pins `KESTREL_AS_OF=2026-11-27` (`config/demo.env`). Every
evaluation run must set it to the dataset's as_of date, or it fails. Leave it unset otherwise.
Settings and adapter choices are in ADR 0011 and `.env.example`.

`make up` loads `config/demo.env` and works offline with
`KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake`. Pids and logs live in `.data/run/`
(`docs/runbooks/local-dev.md`). Never signal a process `scripts/dev.py` didn't record. `reset`
deletes `.env` only with `--delete-env`.

Traces (ADR 0037, which supersedes the Phoenix ADRs 0003 and 0006): there is no trace
server. The API and the worker store spans in `.data/traces.db`, and the app's Activity
panel shows them. Nothing prunes that file; `make reset` deletes it. An old `.data/phoenix`
folder is the owner's: never delete it.

Kev-0.8B (ADR 0015) is out of scope since ADR 0035. Its files in `.data/kev/` are the
owner's: `make reset` never touches them. Never add Kev's dependencies to our lockfile.

## Models

`config/models.yaml` maps roles to models (ADR 0007). Never hard-code a deployment name.

- **Sonnet 5.5** (`claude-sonnet-5-5`): conversation, decider, critic, explainer.
- **Haiku 4.5** (`claude-haiku-4-5`, ADR 0014): router and extractor. It rejects
  `output_config.effort` (`supports_effort: false`), and its cache minimum is 4,096 tokens.
- **Haiku 5.5**: a placeholder (`provisioned: false`).
- To enable a new model, add it to `config/models.yaml` with its capabilities. Then run
  `uv run python scripts/model_smoke.py --role <role>`; it estimates first, and needs
  `--confirm-paid` and the owner's OK.

## Test markers

- No marker: runs in CI. Uses the fake model, recorded responses, `InMemorySpanExporter`
  and `InMemoryTraceStore` (`tests.live_mcp.store_spans_in`).
- `integration`: loads real Hugging Face models. Not run in CI (too slow); run it locally
  before merging a retrieval change. Never calls Foundry.
- `foundry`: calls the real deployment and costs money. Never runs in CI. Run it only on
  purpose, and state the cost first.

## Code conventions

- `src/kestrel/domain/` is pure Python with no I/O and no third-party imports. mypy runs in
  strict mode there. Coverage must be ≥90% on the domain, the router rules and the policy
  gate.
- Ports and adapters: the domain never imports adapters, and `factory.py` is the only
  composition root. Third-party clients (`anthropic`, `chromadb`, `sentence_transformers`,
  `torch`) are imported only inside adapters. `tests/unit/test_architecture.py` enforces
  all three rules.
- Every adapter of a port passes that port's suite in `tests/contract/`, unchanged.
- The Foundry key is read only where the model client is built
  (`factory.build_model_provider`). It never goes into settings, prompts or spans.
- A process that calls no model builds its container with `build_container(...,
  with_model=False)` (the MCP server). `build_model_provider` is then never called.
- The API and the worker take `--mcp-url`, which must be on 127.0.0.1
  (`factory.loopback_url`). Processes start tracing through
  `factory.start_tracing(settings, container.traces)`. The MCP server doesn't trace.
- Policy corpus (ADR 0036): seven documents in `policy/`. Section IDs and titles are API:
  move a section between files, never renumber it. `tests/retrieval/test_policy_corpus.py`
  checks the Markdown against `entitlements.yaml`, one 180-word chunk per section (EQ-2.1
  excepted) and 6,000 words in total. New sections describe process; they never promise
  an outcome the engine doesn't produce. No Markdown emphasis: the Policy page shows
  plain text.
- Retrieval (ADR 0010):
  - `PolicyRetriever.retrieve` takes an employee ID, never a scope. The access filter is
    built from the HR record and runs before scoring.
  - Profiles and `min_score` live in `config/retrieval_profiles.yaml`.
  - Wrap sensitive work in `telemetry.redaction.sensitive_content()`.
- Grounded answers (ADR 0012) go through `GroundedAnswerer` with `grounded_answer.v3`:
  the code answers only when every quote is in the passage it names. `eval/golden/` is
  frozen; it's test fixtures now (ADR 0035).
- MCP tools (ADR 0016, `docs/runbooks/mcp-inspector.md`):
  - Tools take a `conversation_id` or a `request_number`, never an employee ID. The server
    resolves the employee, and someone else's record answers `[not_found]`.
  - Read tools need `Tools.Read` and use `records.reading()`; write tools need
    `Decisions.Write`, except `record_review`, which needs `Reviews.Write` and takes the
    reviewer from the token subject (`TOOL_ROLES`). Errors are `CodedToolError`s
    (`[code] message`).
  - A new tool goes in `TOOL_NAMES` and `READ_TOOLS` or `WRITE_TOOLS`, and in the plan in
    `scripts/inspector_check.py`.
  - The agent calls tools only through `McpToolGateway`.
  - `check_policy` runs the policy engine in the server, on the full records; the graph
    rebuilds the `Evaluation` (`orchestration/policy_check.py`) and applies the gate.
- Orchestration (M4):
  - The router runs `domain/router_rules.py`, then the classifier (`router.v2`, structured
    output). `in_scope` is separate from the type, and `domain/routing.py` decides.
  - The extractor (`extractor.v3`) gets the role bundle, work arrangement and current
    equipment (`list_my_equipment`) as request context, after the catalogue.
  - Pipelines return a `PipelineResult`. Only grounded answer calls a model. Lookup,
    rules-first and guarded hand-off use none.
  - Router thresholds, the run-cost ceiling and the denial sign-off flag live in
    `config/app.yaml`. The $2,500 threshold stays in `policy/entitlements.yaml`.
  - Sync code calls tools through `SyncTools` (it wraps the async gateway).
  - Work inside `sensitive_content()` is stripped at export too (`RedactingSpanExporter`).
- Decision pipelines (ADR 0023):
  - A decision pipeline is a `DecisionPipeline` (`run(request_number, *, signals)`),
    registered by name in `factory.build_pipelines`. `domain.routing.decision_pipeline`
    picks it, so a new one needs one `PIPELINE_FOR` line, never an edit to `_decide`.
  - A pipeline that proposes approve or deny applies the gate itself. Without a gate it
    may only escalate (`UngatedDecisionError`).
  - Every pipeline has a case in `tests/orchestration/pipeline_cases.py` and passes
    `test_decision_pipelines.py` unchanged.
  - The chat drafts `DRAFTED_TYPES` by type. Don't add decision pipelines to the
    conversation graph's `_NODE_FOR`.
  - For an escalation, set `PipelineResult.case_summary` (`why`, `next_step`; plain
    text). The graph's `note_case` step writes it as one work note (ADR 0025), never for
    a private case. Pipelines don't call `add_work_note` themselves.
  - Rules-first decides in-bundle, replacement, over-limit and multi-item requests
    (ADR 0035). Its escalations carry a code-written case summary.
  - `react_reflect` (ADR 0027): the model's tools take no arguments. The pipeline binds
    each call to the request, and an unknown tool or any argument becomes an error
    result, never an MCP call. Clause IDs outside the requester's visible corpus are
    dropped. A cap or a model error escalates.
  - The decider prompt is `react.v2` (ADR 0032): a short "Thought:" before the tool calls
    each turn. Thoughts stay off the spans.
  - Pipelines still take `lines=` (ADR 0028), though nothing calls it since decompose
    was removed (ADR 0035). New pipelines take `lines` too, or join `REQUEST_LEVEL` in
    `pipeline_cases.py`.
- Work queue (ADR 0018): decision runs are `decide:<request number>` jobs. Handlers must
  be idempotent. Queue settings live in `config/app.yaml`. Scripts get records, queue
  and ledger from `factory.build_operations`, never from adapters directly.
- Decision graph (ADR 0019): one thread per request (`decide:<request number>`).
  Reviewers go through `DecisionGraph.resume`, which calls `record_review` before it
  resumes; never resume a paused run with an unchecked review. Node spans carry no graph
  state. Graph state is plain JSON values only.
- Conversation graph (ADR 0019 follow-up): one thread per conversation
  (`conv:<conversation id>`). A chat-captured request is created only on Submit. The
  router runs before the graph, and a sensitive turn keeps no turns: never put employee
  text into graph state before it is routed.
- Decision ledger (ADR 0017): every decision and reviewer action is appended through
  `DecisionLedger`; never update or delete a row. `domain/ledger.py` seals and verifies.
- Clarification loop (ADR 0024): the clarifier writes only the question (plain text, with
  a fixed fallback). Code counts questions (`clarify.max_questions` in `config/app.yaml`,
  equal to the 2 questions the frozen golden cases assume). A still-vague request becomes a
  `vague` case, which the engine escalates with `still_vague` (EQ-11.2).
- Conversation API (ADRs 0020–0022, `src/kestrel/api/`):
  - Every route needs the UI's client token (audience `kestrel-api`).
  - The employee is asserted only when a conversation or reviewer session starts.
    Request bodies refuse extra fields, so never add an employee ID to one.
  - Cards are `api.cards.Card` with `card_schema_version` ("2" since `trace_url` was
    removed, ADR 0037). Removing or renaming a field bumps the version.
  - A multi-item decision stores one row per line (`DecisionRecord.lines`, from the gate or
    `PipelineResult.lines`); the Multi-item outcome card is built from them (ADR 0022).
  - FastAPI's native telemetry stays off; `api.<route>` spans are the roots.
  - `factory.build_service` wires the API, both graphs and the worker's handlers.
  - Sync routes run on FastAPI's threadpool, so they never get the container's SQLite
    connection. Use `DirectoryThroughAccess` or a per-call connection, as `build_service`
    does. Test new routes with SQLite records, not only memory.
  - Read routes (ADR 0033): `GET …/conversations/{id}/requests` (My requests),
    `GET …/reviewer-sessions/{id}/queue` (Review queue), and
    `GET …/conversations/{id}/policy[/{section_id}]` (Policy).
  - The queue returns work notes as plain text (`format: "text"`). A private case has only
    the employee's ID, name and office: no summary, notes, equipment or steps.
  - The Policy routes filter with `policy_all`'s access filter, built from the bound
    employee's HR record (`api/policy.py`). A restricted section returns exactly the same
    404 as a missing one.
- Streamlit UI (ADR 0029, `app/`):
  - Pages live in `app/views/`, never `app/pages/`: a `pages/` folder breaks `AppTest`.
  - The "Sign in as" picker offers the five demo personas in `app.session.PERSONAS`
    (ADR 0036). `session.employees()` stays the whole seed.
  - The UI calls the API only through `app.api_client.ApiClient`. It sends an employee ID
    only when a conversation or reviewer session starts.
  - Cards render through `app.components.cards.render_card`. Payload text goes through
    `st.text` only (never Markdown). Citation chips appear only for corpus section IDs,
    and no card links a trace.
  - The Activity panel (`app/components/activity.py`) renders through `st.text` and
    `st.code` only. Its expander labels are built in code, never taken from the payload.
  - UI tests are `AppTest` against the real API in process (`tests/ui/conftest.py`
    injects `ApiClient(TestClient)`). AppTest scripts passed to `from_function` take no
    type annotations.
- chromadb runs in-process only. CI ignores four server-only advisories for 1.5.9
  (ADR 0010), and a test fails if the server is used or chromadb is upgraded.
- Sonnet 5.5 request rules (see `adapters/foundry/claude.py`):
  - set `output_config.effort` explicitly (never for a model with `supports_effort: false`)
  - send no `thinking`, `temperature` or `top_p`
  - no assistant prefill
  - no forced `tool_choice`: use `auto` with `strict` tools, or structured outputs
  - read only `text` blocks from the response
- Prompt caching (ADR 0004): order every prompt from stable to volatile (tools → system →
  policy context for the visibility class → request context → loop turns). Nothing volatile
  goes before breakpoint 2.
- Spans: OpenInference attributes. Wrap work in `correlate(...)` so every span carries the
  correlation IDs. Content from sensitive requests is redacted at source.
- Activity (ADR 0037):
  - The flow is spans → `RedactingSpanExporter` → `StoringSpanExporter` → `TraceStore`
    (SQLite or memory). `domain/activity.present` turns them into runs and steps.
  - The presenter reads an allow-list of attributes. A new step kind means a new branch
    there and a test in `tests/unit/test_activity.py`.
  - Model calls outside ReAct go through `telemetry.llm.traced_complete` (a `model.call`
    span with tokens and cost, never the prompt).
  - Polled read routes run with `span(..., stored=False)` (`not_stored()`), so page loads
    never fill the store.
  - The activity routes check ownership: the employee's own conversation and requests, or
    a request on an active reviewer's queue. A private run shows only "Handed off
    privately".
- All local data lives under `.data/` (gitignored).
