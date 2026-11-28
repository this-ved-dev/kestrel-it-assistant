# Kestrel IT Equipment Assistant

An internal assistant for Kestrel Analytics, a fictional consulting firm. An employee
describes the equipment they need in plain language and confirms what was understood. An
agent then investigates the request with four tools on a local MCP server and proposes a
decision. Deterministic code has the final say: it **approves** or **denies** only when
policy is unambiguous, and **escalates** everything else to a human reviewer, with the
reason and every step taken. Employees can also ask policy questions and get answers
with citations.

**The model proposes, code decides. When in doubt, escalate.** The requirements are in
[PROJECT_BRIEF.md](PROJECT_BRIEF.md); the decisions behind the design are in
[docs/adr/](docs/adr/).

```text
Streamlit (4 pages) -> Service -> intake guard (rules, then Haiku 4.5)
                               -> ReAct agent (Sonnet 5.5) --MCP--> MCP server: 4 tools
                               -> critic, then the policy gate decides
                               -> SQLite: status, steps and a hash-chained ledger row
```

## Run it

Offline and free, with no keys (a fake model that follows the real tool results):

```bash
uv sync
KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake make up   # http://127.0.0.1:8501
make down
```

Live, with Claude on Microsoft Foundry: put `ANTHROPIC_FOUNDRY_API_KEY` and
`ANTHROPIC_FOUNDRY_RESOURCE` in `.env` (`make up` creates it from `.env.example`, with a
fresh MCP signing key), then run `make up`. `uv run python -m kestrel.check` says whether
the configuration is complete, without starting anything.

In containers (one image, two containers, the UI on the host's loopback only):

```bash
docker compose up --build                                   # live
KESTREL_LLM_PROVIDER=fake docker compose up --build         # offline
```

Details: [local stack](docs/runbooks/local-dev.md), [the demo](docs/runbooks/demo.md) and
[the submission PDF](docs/runbooks/submission.md).

## The four tools

| Tool | Returns or does |
|---|---|
| `get_employee_info(employee_id)` | role, tenure, equipment on file |
| `get_policy_limits(role)` | what the role may have and how often |
| `check_request_eligibility(employee_id, item)` | within policy or not, with reasons and clauses |
| `flag_for_human_review(employee_id, request, reason)` | escalates the request; repeating it changes nothing |

The model never chooses whose data is read: the agent's code fills `employee_id`, `role`
and `request`, and the server refuses any value the run's token doesn't name
([ADR 0002](docs/adr/0002-mcp-tools-and-run-scoped-tokens.md)).

## Tests

```bash
uv run pytest -m "not integration and not foundry"   # what CI runs: offline, no network
uv run pytest -m integration                         # the real retrieval models (local only)
uv run pre-commit run --all-files                    # ruff, mypy, gitleaks, yamllint, markdownlint
```

CI (`.github/workflows/ci.yml`) also gates coverage (90% on the domain, the MCP tools, the
agent and the service), scans secrets over the whole history and the locked dependencies,
and builds and starts the container stack. Tests marked `foundry` call the real model and
cost money; they never run in CI.

## Layout

| Path | What |
|---|---|
| `app/` | Streamlit: Request, My requests, Review, Ask policy |
| `src/kestrel/service.py` | Everything the UI does: intake, submit, review, ask |
| `src/kestrel/agent/` | Intake, the ReAct loop, reflection, concluding a run |
| `src/kestrel/mcp_server/` | The four tools (`functions.py`), the server and token checks |
| `src/kestrel/domain/` | Pure Python: policy engine, gate, ledger, prompts, retrieval types |
| `src/kestrel/ports/`, `adapters/` | Interfaces and their SQLite, Foundry, Chroma and fake implementations |
| `src/kestrel/retrieval/` | Policy corpus, indexing, hybrid retrieval, evidence-checked answers |
| `src/kestrel/factory.py` | The only place adapters are chosen and wired |
| `config/` | Models and roles, app limits, retrieval profiles, the demo clock |
| `policy/` | Seven policy documents and `entitlements.yaml`, the source of every number |
| `prompts/` | Versioned prompt templates |
| `data/seed/` | 20 employees and their assets |
| `scripts/` | `dev.py` (make targets), keys, reindex, ledger check, model smoke, submission |

Conventions for working in this repository are in [CLAUDE.md](CLAUDE.md).
