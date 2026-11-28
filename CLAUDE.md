# CLAUDE.md

Conventions for working on the Kestrel IT Equipment Assistant. `PROJECT_BRIEF.md` is the
requirements source; `docs/adr/` records every decision since. Keep this file current.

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
  - build a custom dashboard or trace viewer (Phoenix is the viewer)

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
uv run pytest -m "not integration and not foundry"   # what CI runs; no network, no Phoenix
uv run pytest -m integration                     # real embedding/rerank models (downloads once)
uv run pre-commit run --all-files                # ruff, mypy, gitleaks, yamllint, markdownlint
uv run python scripts/reindex.py                 # sync the policy index (incremental)
KESTREL_AS_OF=2026-11-27 uv run python scripts/answerability_eval.py  # free (fake model), traced to Phoenix; --provider foundry estimates, then needs --confirm-paid
uv run python scripts/foundry_smoke.py           # paid (~$0.01): Foundry call + caching check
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
uv run python scripts/safety_net.py              # enqueue runs for requests that have none (ADR 0018)
uv run python scripts/submission/one_tool_check.py     # minimal one-tool MCP server + client, free
uv run python scripts/submission/run_four_requests.py  # the 4 test requests; --confirm-paid (~$0.12, ask first)
uv run --with playwright==1.58.0 --with pypdf python scripts/submission/build_pdf.py  # submission PDF (docs/runbooks/submission-pdf.md)
```

Offline, free and deterministic: `KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake`.
Recorded responses (ADR 0031): `KESTREL_LLM_PROVIDER=replay` answers from `tests/cassettes/`,
free and offline; a miss fails loudly. `record` is paid: state the cost and get the owner's
OK first. A prompt change misses on purpose; re-record those entries deliberately.
Clock (ADR 0013): the demo pins `KESTREL_AS_OF=2026-11-27` (`config/demo.env`). Every
evaluation run must set it to the dataset's as_of date, or it fails. Leave it unset otherwise.
Settings and adapter choices are in ADR 0011 and `.env.example`.

`make up` loads `config/demo.env` and works offline with
`KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake`. Pids and logs live in `.data/run/`
(`docs/runbooks/local-dev.md`). Never signal a process `scripts/dev.py` didn't record. `reset`
deletes `.env` only with `--delete-env`.

Phoenix (local trace viewer, ADR 0003); `make up` starts it (ADR 0030), or run it by hand:

```bash
PHOENIX_WORKING_DIR=$PWD/.data/phoenix PHOENIX_HOST=127.0.0.1 PHOENIX_PORT=6006 \
PHOENIX_GRPC_PORT=4317 uvx --from arize-phoenix==22.1.0 phoenix serve
```

UI: <http://127.0.0.1:6006> (OTLP/HTTP on the same port, gRPC on 4317; ADR 0006).

Kev-0.8B (router candidate for M7, ADR 0015) runs as its own `kev.serve` process on
127.0.0.1:8009, from `.data/kev/` with its own venv. Setup, verification, start and stop are
in `docs/runbooks/kev.md`. Never add Kev's dependencies to our lockfile, and never bind it
beyond localhost.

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

- No marker: runs in CI. Uses the fake model, recorded responses and `InMemorySpanExporter`.
  Tests never need Phoenix running.
- `integration`: loads real Hugging Face models. Runs in CI from the model cache, and never
  calls Foundry.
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
  (`factory.loopback_url`). Processes start tracing through `factory.start_tracing`.
- Retrieval (ADR 0010):
  - `PolicyRetriever.retrieve` takes an employee ID, never a scope. The access filter is
    built from the HR record and runs before scoring.
  - Profiles and `min_score` live in `config/retrieval_profiles.yaml`.
  - Wrap sensitive work in `telemetry.redaction.sensitive_content()`.
- Grounded answers (ADR 0012) go through `GroundedAnswerer` with `grounded_answer.v2`:
  the code answers only when every quote is in the passage it names. The answerability
  set is `eval/answerability/`, separate from the frozen `eval/golden/`.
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
  - The router runs `domain/router_rules.py`, then the classifier (`router.v1`, structured
    output). `in_scope` is separate from the type, and `domain/routing.py` decides.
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
  - Plan-and-execute with a critic (ADR 0026) decides over-limit requests: `decider`
    drafts (`planner.v1`), `critic` checks (`critic.v1`), at most 2 revisions. Cited
    clauses not in the standard or the engine's evaluation are dropped; any model
    failure or unusable reply escalates. Card text stays the fixed `explain(gate)`.
  - `react_reflect` (ADR 0027): the model's tools take no arguments. The pipeline binds
    each call to the request, and an unknown tool or any argument becomes an error
    result, never an MCP call. Clause IDs outside the requester's visible corpus are
    dropped. A cap or a model error escalates.
  - The decider prompt is `react.v2` (ADR 0032): a short "Thought:" before the tool calls
    each turn. Thoughts stay off the spans.
  - `decompose_route` (ADR 0028) decides multi-item requests. Code routes each line,
    and each sub-pipeline runs once with `lines=`. A line-scoped run leaves the
    request-level checks (employee record, delivery, cost threshold) to decompose. New
    pipelines take `lines` too, or join `REQUEST_LEVEL` in `pipeline_cases.py`.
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
  equal to the golden set's `CLARIFY_MAX_TURNS`). A still-vague request becomes a
  `vague` case, which the engine escalates with `still_vague` (EQ-11.2).
- Conversation API (ADRs 0020–0022, `src/kestrel/api/`):
  - Every route needs the UI's client token (audience `kestrel-api`).
  - The employee is asserted only when a conversation or reviewer session starts.
    Request bodies refuse extra fields, so never add an employee ID to one.
  - Cards are `api.cards.Card` with `card_schema_version`. Removing or renaming a field
    bumps the version.
  - A private case's card never has a trace link.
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
    the employee's ID, name and office: no summary, notes, equipment or trace link.
  - The Policy routes filter with `policy_all`'s access filter, built from the bound
    employee's HR record (`api/policy.py`). A restricted section returns exactly the same
    404 as a missing one.
- Streamlit UI (ADR 0029, `app/`):
  - Pages live in `app/views/`, never `app/pages/`: a `pages/` folder breaks `AppTest`.
  - The UI calls the API only through `app.api_client.ApiClient`. It sends an employee ID
    only when a conversation or reviewer session starts.
  - Cards render through `app.components.cards.render_card`. Payload text goes through
    `st.text` only (never Markdown). Citation chips appear only for corpus section IDs,
    and a private card never shows a trace link.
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
- All local data lives under `.data/` (gitignored).
