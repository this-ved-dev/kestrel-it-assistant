# Architecture decision records

What we decided along the way, and why. The process is in [0001](0001-record-decisions-as-adrs.md); new records start
from [template.md](template.md). Superseded records stay, with their status pointing to the
record that replaced them.

| # | Decision | Status | Milestone |
|---|---|---|---|
| [0001](0001-record-decisions-as-adrs.md) | Record significant decisions as ADRs, when they are made | Accepted | M0 |
| [0002](0002-python-tooling.md) | Python 3.12 with uv; ruff, mypy (strict on the domain), pre-commit | Accepted | M0 |
| [0003](0003-phoenix-and-trace-conventions.md) | Run Phoenix 22.1.0 locally with uvx; trace with OpenInference conventions | Superseded by [0037](0037-activity-panel-replaces-phoenix.md) (attribute names stay) | M0 |
| [0004](0004-prompt-caching-on-foundry.md) | Prompt caching on Foundry with a stable-to-volatile prompt layout | Accepted | M0 |
| [0005](0005-no-branch-protection.md) | No branch protection on main; PR per slice, rebase-merged once CI is green | Accepted | M0 |
| [0006](0006-phoenix-default-ports.md) | Run Phoenix on its default ports now that the old stack is gone | Superseded by [0037](0037-activity-panel-replaces-phoenix.md) | M0 |
| [0007](0007-model-roles-sonnet-and-haiku.md) | Sonnet 5.5 and Haiku 5.5 by role; Haiku a placeholder until provisioned | Accepted | M0 |
| [0008](0008-policy-source-of-truth.md) | Structured entitlements are the source of truth; a drift test keeps the Markdown in step | Accepted | M1 |
| [0009](0009-policy-engine-decision-rules.md) | How the deterministic policy engine resolves ambiguous cases | Accepted | M1 |
| [0010](0010-retrieval-adapted-from-week-6.md) | Adapt Week 6 retrieval: access filter from the HR record, incremental index, profiles, no-answer rule | Accepted | M2 |
| [0011](0011-ports-and-adapters.md) | Ports and adapters with one composition root chosen by settings; credentials read only there | Accepted | M2 |
| [0012](0012-evidence-checked-answers.md) | Answer only when every quote is in its passage; a 65-question answerability set measures it | Accepted | M2 |
| [0013](0013-demo-and-evaluation-clock.md) | Pin KESTREL_AS_OF to the dataset date for the demo; evaluation runs fail otherwise | Accepted | M2 |
| [0014](0014-haiku-4-5-for-router-and-extractor.md) | Haiku 4.5 for router and extractor; per-model effort support and cache minimum | Accepted; amended by [0038](0038-lean-production-ready-core.md) | M2 |
| [0015](0015-kev-local-server.md) | Run Kev-0.8B with its own kev.serve on localhost, isolated behind HTTP; weights verified | Superseded by [0035](0035-mvp-scope-for-the-client-demo.md) | M2 |
| [0016](0016-mcp-server-version-and-auth.md) | MCP server on SDK 2.3.0 over streamable HTTP; local HS256 tokens with roles; scope from records, strict schemas | Accepted; amended by [0038](0038-lean-production-ready-core.md) | M3 |
| [0017](0017-decision-ledger.md) | Append-only, hash-chained decision ledger in SQLite; scripts/verify_ledger.py checks it | Accepted | M4 |
| [0018](0018-work-queue.md) | Decision runs from a SQLite work queue: leases, a concurrency limit, retries with backoff, idempotent keys and a safety net | Superseded by [0038](0038-lean-production-ready-core.md) | M4 |
| [0019](0019-decision-graph-and-review-resume.md) | Decision runs as a LangGraph graph with a SQLite checkpointer; reviewers resume it after the server accepts their review | Superseded by [0038](0038-lean-production-ready-core.md) | M4 |
| [0020](0020-authorisation-layers.md) | Authorisation layers: a UI client token, the employee asserted once and bound, reviewer sessions, role-scoped MCP tokens | Accepted; amended by [0038](0038-lean-production-ready-core.md) | M4 |
| [0021](0021-denial-signoff-flag.md) | Denial sign-off is one config flag, applied by the gate and by record_decision | Accepted | M4 |
| [0022](0022-card-schema.md) | A versioned card schema built in code from replies and request records | Superseded by [0038](0038-lean-production-ready-core.md) | M4 |
| [0023](0023-decision-pipelines-behind-one-protocol.md) | Decision pipelines behind one protocol, registered by name in build_pipelines; a shared suite every pipeline passes | Superseded by [0038](0038-lean-production-ready-core.md) | M5 |
| [0024](0024-clarification-loop.md) | The clarification loop: the model asks, code counts, a still-vague request goes to a reviewer (EQ-11.2) | Superseded by [0038](0038-lean-production-ready-core.md) | M5 |
| [0025](0025-case-summary-work-note.md) | A pipeline's case summary reaches the reviewer as one work note, in its own graph step; never for a private case | Superseded by [0038](0038-lean-production-ready-core.md) | M5 |
| [0026](0026-plan-execute-critic.md) | Plan-and-execute with a separate critic for over-limit requests: 2 revisions, real clauses only, failures escalate, the gate decides | Superseded by [0035](0035-mvp-scope-for-the-client-demo.md) | M5 |
| [0027](0027-react-with-self-reflection.md) | Off-catalogue requests go to ReAct with a separate critic: request-bound read tools, 8 steps, 2 revisions, invalid clauses dropped, model failures escalate, the gate decides | Proposed; amended by [0038](0038-lean-production-ready-core.md) | M5 |
| [0028](0028-decompose-and-route.md) | Multi-item requests go to decompose-and-route: lines routed by code from the engine's evaluation, each sub-pipeline run once with lines=, rows combined with the request-level checks, the gate decides | Superseded by [0035](0035-mvp-scope-for-the-client-demo.md) | M5 |
| [0029](0029-streamlit-client.md) | The Streamlit UI is a thin client of the Conversation API; the chat polls for decisions with a timed fragment | Superseded by [0038](0038-lean-production-ready-core.md) | M6 |
| [0030](0030-local-process-management.md) | Run the local stack from scripts/dev.py: pid files in .data/run, signal only pids still ours, 127.0.0.1 binds, an allow-listed reset that lists first and never touches .data/kev | Accepted; amended by [0038](0038-lean-production-ready-core.md) | M6 |
| [0031](0031-recorded-model-responses.md) | Record real model calls once as cassettes keyed by the full prompt; replay them offline and free | Superseded by [0035](0035-mvp-scope-for-the-client-demo.md) | M5 |
| [0032](0032-react-thought-each-turn.md) | The ReAct decider writes a short "Thought:" before its tool calls each turn (react.v2); spans stay content-free | Proposed; amended by [0038](0038-lean-production-ready-core.md) | M5 |
| [0033](0033-ui-read-routes.md) | Serve My requests, the Review queue and Policy from scoped read routes: MCP-scoped requests, an active-reviewer queue with plain-text work notes and minimal private cases, Policy filtered by the HR record with restricted = missing | Superseded by [0038](0038-lean-production-ready-core.md) | M6 |
| [0035](0035-mvp-scope-for-the-client-demo.md) | Cut to an MVP: the six reference conversations live plus the Week 7 rubric; delete plan-and-execute, decompose, evaluation, cassettes, the safety net and Kev | Accepted; amended by [0038](0038-lean-production-ready-core.md) | M6 |
| [0036](0036-five-personas-and-seven-policy-documents.md) | Offer five demo personas in the picker (reference 5 runs as Priya); split the policy into seven documents with every section ID kept, delete the planted copy, guard the Markdown against entitlements.yaml | Accepted; amended by [0038](0038-lean-production-ready-core.md) | M6 |
| [0037](0037-activity-panel-replaces-phoenix.md) | Show each run's steps in the app's Activity panel from a local trace store (inputs and outputs, never prompts; private runs show one marker); remove Phoenix, card schema 2 | Superseded by [0038](0038-lean-production-ready-core.md) | M6 |
| [0038](0038-lean-production-ready-core.md) | Cut to a lean, production-ready core: two processes, the lab's four tools with code-filled IDs, one ReAct agent with reflection, a plain UI with Show steps | Accepted | M1 (lean) |
