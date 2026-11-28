# CLAUDE.md

Conventions for working on the Kestrel IT Equipment Assistant. `PROJECT_BRIEF.md` is the
requirements source; `docs/adr/` records the decisions behind the design (0001 is the
overview). Keep this file current.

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
    model's short `Thought:` line may appear in "Show steps" (ADR 0003)
  - build a dashboard or trace viewer beyond that "Show steps" list

## Git

- Trunk-based, with short-lived branches: `feat/…`, `fix/…`, `chore/…`, `docs/…`.
  Conventional Commits, small commits.
- TDD is visible in history: a `test: … (red)` commit, then `feat: … (green)` (or `fix:`).
  Deletions are `chore:`.
- No branch protection. Every change goes through a PR; merge your own PR only when CI is
  green, with a **rebase merge** (never squash).
- End commit messages with the `Co-Authored-By` and `Claude-Session` lines the harness
  provides.

## Commands

```bash
uv sync                                              # install (Python 3.12, locked deps)
uv run pytest -m "not integration and not foundry"   # what CI runs; no network
uv run pytest -m integration                         # real embedding/rerank models (downloads once)
uv run pre-commit run --all-files                    # ruff, mypy, gitleaks, yamllint, markdownlint
uv run python -m kestrel.check                       # is the configuration complete? writes nothing
make up                                              # both processes on 127.0.0.1, prints URLs
make status                                          # each process: running, stopped or "port in use, not ours"
make down                                            # SIGTERM only pids in .data/run/ still ours; ARGS=--force adds SIGKILL
make reset                                           # lists what it deletes, then asks; ARGS=--yes; never .data/kev
docker compose up --build                            # the same stack in containers (UI on 127.0.0.1:8501)
uv run python -m kestrel.mcp_server                  # MCP server alone, 127.0.0.1:8765/mcp
uv run python scripts/reindex.py                     # sync the policy index (incremental)
uv run python scripts/verify_ledger.py               # check the decision ledger's hash chain
uv run python scripts/mcp_token.py --role Tools.Read --employee KES-1001 --request REQ-000001
uv run python scripts/model_smoke.py --role intake   # estimate; add --confirm-paid to send (~$0.01)
uv run python scripts/submission/one_tool_check.py   # minimal one-tool MCP server + client, free
uv run python scripts/submission/run_four_requests.py --offline   # the four requests; --confirm-paid is live
uv run --with playwright==1.58.0 --with pypdf python scripts/submission/build_pdf.py   # the PDF
```

Offline, free and deterministic: `KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake`.
The offline model follows the real tool results, so the whole flow runs without Foundry.

Clock (ADR 0006): the demo pins `KESTREL_AS_OF=2026-11-27` (`config/demo.env`,
`compose.yaml`) to match the seed data. Every evaluation run must set it to the dataset's
`as_of` date. Leave it unset otherwise.

`make up` (`scripts/dev.py`, `docs/runbooks/local-dev.md`) loads `config/demo.env`, runs the
configuration check, seeds, reindexes, then starts the MCP server and Streamlit. Pids and
logs live in `.data/run/`. Never signal a process `scripts/dev.py` didn't record. `reset`
deletes `.env` only with `--delete-env`.

Owner's files: `.data/kev/` (Kev-0.8B, out of scope) and an old `.data/phoenix/` are never
deleted, and `make reset` never touches them. Never add Kev's dependencies to our lockfile.

## Models

`config/models.yaml` maps roles to models (ADR 0003). Never hard-code a deployment name.

- **Sonnet 5.5** (`claude-sonnet-5-5`): `decider`, `critic`, `answerer`.
- **Haiku 4.5** (`claude-haiku-4-5`): `intake`. It rejects `output_config.effort`
  (`supports_effort: false`), and its cache minimum is 4,096 tokens.
- **Haiku 5.5**: a placeholder (`provisioned: false`).
- To enable a new model, add it to `config/models.yaml` with its capabilities. Then run
  `uv run python scripts/model_smoke.py --role <role>`; it estimates first, and needs
  `--confirm-paid` and the owner's OK.

## Test markers

- No marker: runs in CI. The offline model, SQLite in `tmp_path`, and the four tools served
  over MCP on localhost (`tests/tools/serving.py`).
- `integration`: loads the real Hugging Face models. Not run in CI (too slow); run it
  locally before merging a change to retrieval, the policy documents or the retrieval
  profiles. Never calls Foundry.
- `foundry`: calls the real deployment and costs money. Never runs in CI. Run it only on
  purpose, and state the cost first.

CI (`.github/workflows/ci.yml`) gates coverage at 90% on `domain/`, `mcp_server/`, `agent/`
and `service.py`, and 95% overall.

## Code conventions

- **Layers** (ADR 0001):
  - `src/kestrel/domain/` is pure Python with no I/O and no third-party imports; mypy is
    strict there.
  - Ports and adapters: the domain never imports adapters, and `factory.py` is the only
    composition root.
  - Client libraries (`anthropic`, `chromadb`, `sentence_transformers`, `torch`) are
    imported only inside adapters.
  - The agent never imports the record, run or ledger ports, the MCP server or `sqlite3`.
  - FastAPI, LangGraph and OpenTelemetry stay out.
  - `tests/unit/test_architecture.py` enforces each of these.
- Every adapter of a port passes that port's suite in `tests/contract/`, unchanged.
- **Configuration:**
  - A file or credential the app needs is read in `factory.check_configuration`, so the
    app, `make up` and the container all fail fast on it.
  - The Foundry key is read only in `factory.build_model_provider`. It never goes into
    settings, prompts, steps or logs.
  - The MCP server builds no model and no index.
- **MCP tools** (ADR 0002):
  - The lab's four signatures (`employee_id`, `role`, `request`). The plain functions live
    in `mcp_server/functions.py`, unit-tested in `tests/tools/`, and are served by
    `mcp_server/server.py`.
  - The agent's code fills the scope arguments, never the model. The server rejects a
    value the run's token doesn't name.
  - Reading tools need `Tools.Read`; `flag_for_human_review` needs `Decisions.Write`.
  - Errors are `[code] message`, never a stack trace.
  - The server listens on 127.0.0.1 only, and the app accepts only a 127.0.0.1 MCP URL
    (`factory.loopback_url`).
- **The agent** (`src/kestrel/agent/`, ADR 0003):
  - `intake.py` runs the rules, then the `intake` role (`intake.v1`); it never falls back
    to the large model.
  - `loop.py` is the `DecisionAgent` (`agent.v1`, `agent_critic.v1`), and
    `reflection.py` checks a proposal in code.
  - `decide.py` (`conclude`) applies the gate, then flags by code when the gate escalates.
  - It calls tools only through a `RunTools` (`McpRunTools`), with a fresh token per call.
    The model's tools take only `item` or `reason`.
  - Its limits (steps, revisions, model and tool timeouts, run deadline) live in
    `config/app.yaml` under `agent:`.
- **The gate** (ADR 0004):
  - `apply_gate` decides, and `apply_gate(..., flagged=True)` always escalates.
  - A new gate rule goes in `GATE_RULES`, with a test in `tests/unit/test_gate.py`.
  - Every number the engine checks lives in `policy/entitlements.yaml`; the $2,500
    threshold stays there.
- **SQLite** (ADR 0006):
  - A write that checks before it changes runs inside `write_transaction`
    (`BEGIN IMMEDIATE`).
  - A decision run's writes go through `RunStore` (`ports/runs.py`).
  - Run times and usage limits use the real clock, never `KESTREL_AS_OF`.
  - New columns go in `_ADDED_REQUEST_COLUMNS`, with a `SCHEMA_VERSION` bump.
  - The ledger is append-only: never update or delete a row.
- **Policy corpus** (ADR 0007):
  - Seven documents in `policy/`. Section IDs and titles are API: move a section between
    files, never renumber it.
  - `tests/retrieval/test_policy_corpus.py` checks the Markdown against
    `entitlements.yaml`, one 180-word chunk per section (EQ-2.1 excepted), and 6,000
    words in total.
  - New sections describe process; they never promise an outcome the engine doesn't
    produce.
  - No Markdown emphasis: the app shows plain text.
- **Retrieval and answers** (ADR 0007):
  - `PolicyRetriever.retrieve` takes an employee ID, never a scope. The access filter is
    built from the HR record and runs before scoring.
  - Profiles, `min_score` and the models' pinned commits live in
    `config/retrieval_profiles.yaml`. Changing a revision re-embeds on the next start.
  - Answers go through `GroundedAnswerer` (`grounded_answer.v3`): the code answers only
    when every quote is in the passage it names.
  - `eval/golden/` is frozen test fixtures.
  - chromadb runs in-process only, with telemetry off. CI ignores four server-only
    advisories for 1.5.9, and a test fails if the server is used or chromadb is upgraded.
- **The service** (`service.py`) is everything the UI does. It stores nothing before
  Submit, hands a sensitive request to a person with no model call and no steps, and
  escalates on any failure during a run (ADR 0005).
- **Streamlit** (`app/`):
  - Pages live in `app/views/`, never `app/pages/`: a `pages/` folder breaks `AppTest`.
  - Pages call only `session.service()`; a call that fails goes through
    `session.show_error`, and `session.ready()` turns a configuration error into one safe
    line.
  - Text from records and the model goes through `st.text`, never Markdown.
  - The "Sign in as" picker offers `app.session.PERSONAS`.
  - UI tests are `AppTest` over the real service (`tests/ui/conftest.py`).
  - `.streamlit/config.toml` hides error details and the developer toolbar, and makes no
    outside calls.
- **Logs** (`kestrel.logs`): JSON lines with the fields in `FIELDS` only. Loggers are
  named under `kestrel.`. Never log employee free text, a prompt or a credential.
- **Containers** (`Dockerfile`, `compose.yaml`, tested by `tests/unit/test_container.py`):
  - non-root, read-only, models baked in and offline
  - only the UI port is published, on the host's 127.0.0.1
  - the Foundry key reaches the app container, never the MCP container
- **Sonnet 5.5 request rules** (see `adapters/foundry/claude.py`):
  - set `output_config.effort` explicitly (never for a model with `supports_effort: false`)
  - send no `thinking`, `temperature` or `top_p`
  - no assistant prefill
  - no forced `tool_choice`: use `auto` with `strict` tools, or structured outputs
  - read only `text` blocks from the response
- **Prompt caching** (ADR 0003): order every prompt from stable to volatile (tools →
  system → policy context for the visibility class → request context → loop turns).
  Nothing volatile goes before breakpoint 2.
- All local data lives under `.data/` (gitignored).
