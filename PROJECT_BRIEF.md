# Project brief: Kestrel IT Equipment Assistant (local edition)

You are the engineering lead on this project. Plan it first, then build it test-first. **Everything runs on my local machine.** There is no cloud infrastructure and no ServiceNow. The employee and reviewer interface is a **Streamlit** app, and traces go to a local **Arize Phoenix** server. Set up version control and CI properly. Read this whole brief before doing anything. Then start in **plan mode** and wait for my approval of the plan.

The reference implementation for the RAG pipeline is my Week 6 project at `../Week6` (`/Users/Vedant.Misra/Desktop/Assignments/Week6`). Read its `README.md`, `docs/ARCHITECTURE.md`, `src/policy_rag/` and `tests/` before planning (section 4.2).

---

## 1. The scenario we're solving

### The company
**Kestrel Analytics** is a fictional data and consulting firm with about 1,400 people. It's hybrid, with offices in New York, Austin and Dublin, and about 30% of staff are fully remote. IT has 14 people, and three of them spend most of their week on equipment requests.

For this project we model a **slice of 20 employees and 20 tracked hardware assets** (section 5). Our own local systems of record stand in for the HR feed, the asset register, the request queue and the policy knowledge base.

### The problem today
Employees ask for equipment through the service desk, for example "I need a second monitor" or "my laptop is 4 years old and slow, can I get a replacement?". A technician picks up the ticket, looks up who the person is, what they already have and what their role entitles them to, then decides. That causes three problems:

1. **Slow.** Routine requests take about 6 days. One senior engineer waited 11 days for a monitor while her ticket bounced between a queue, her manager and a technician checking an outdated policy PDF.
2. **Inconsistent.** The same request gets different outcomes depending on who picks it up. A sales-ops analyst had a laptop replacement approved the same day with no checks, even though his laptop was 3 years 2 months old, under warranty, inside the 4-year refresh cycle, and had no logged faults.
3. **Not auditable.** Last year's audit found that about 18% of approvals didn't match written policy, with no record of why exceptions were granted. About 60% of IT's handling time goes on lookups rather than judgment.

Employees also can't easily find out what they're entitled to. Questions like "how many monitors can I have?" become tickets too.

**The core problem is inconsistency, not just speed.**

### The people involved

| Persona | Wants | Frustrated by |
|---|---|---|
| Requester (Priya, senior data engineer; Marcus, sales ops) | A fast, clear answer with a reason | Silence, then a decision with no explanation |
| IT reviewer (Dana, IT support lead) | Only see cases that genuinely need a human | Repeating the same lookups 40 times a week |
| Policy owner (Tom, IT director) | Policy applied the same way every time; to know when it's out of date | Finding out about exceptions months later |
| Finance and audit (Lena) | Every decision traceable to a policy clause and to the exact steps that produced it | Approvals with no rationale |
| Security (Raj) | No unmanaged or non-standard devices slipping through | "Just buy this specific model" requests |

### What the system does
An **IT equipment assistant**, a chat page in a local Streamlit app, talks to the employee. Behind it, our backend does the following:

- answers policy questions with citations
- captures equipment requests, asking clarifying questions when needed
- creates the request record in our local request store
- decides the request: **approve**, **deny**, or **escalate** to a human reviewer with a ready-made case summary

**The guiding principle: the agent decides only when policy is unambiguous. When in doubt, it escalates with a summary.** A wrong approval costs money and creates audit findings, and a wrong denial costs trust. An escalation costs a few minutes of a reviewer's time. The system is deliberately biased toward escalation.

### Reference conversations (these must be acceptance tests)

1. **Policy question.** Marcus asks, "How often can I get a new laptop?" The assistant answers from the Equipment Standard with a citation (the laptop refresh clause) and a link to the policy section. No request is created.
2. **Clear approval: Priya's monitor.** Priya says, "I need a second monitor for the migration project." She's a Senior Engineer in Data Platform. Her role allows up to two external monitors, and she has one, issued 14 months ago. The assistant shows a Confirm request card (one monitor, her justification, delivery location), and Priya submits it. The chat shows the request number straight away. The request is approved and cites the monitor clause. It's routed to fulfilment, and the reply notes that her home-office monitor counts toward the total.
3. **Clear denial: Marcus's laptop.** Marcus says, "My laptop is slow, can I get a new one?" His laptop is 3 years 2 months old, the refresh cycle is 4 years, and there are no logged faults. The engine proposes a denial with the reason. Because denials need human sign-off by default in v1 (section 4.5), Marcus sees an **Awaiting sign-off** card: the reason, the cited refresh clause, and that a reviewer will confirm it, roughly when. It doesn't present the denial as final. When a reviewer confirms it, or when the sign-off flag is off, he gets the final **Denied** card, worded politely. Both cards give a next step: a confirmed hardware fault qualifies for early replacement under the early-replacement clause, and the assistant offers to open a diagnostic ticket. A denial is never a dead end.
4. **Escalation: Aisha's workstation.** Aisha is a UX researcher. She asks for a high-end GPU workstation for a new ML-based usability project. Her role's catalogue doesn't include workstations but doesn't forbid them, and she gives a business reason. The request is escalated to the "IT Equipment Review" queue with a summary:
   - role and current equipment
   - relevant clauses
   - why it's ambiguous ("role and equipment mismatch with a stated business justification")
   - a suggested next step ("needs manager and budget-owner sign-off")

   Aisha is told a reviewer will look at it, and roughly when.
5. **Vague request: clarify first.** "I need better equipment." The assistant asks what's not working and what item they have in mind before creating anything.
6. **Sensitive request: private hand-off.** A request that mentions a medical or accessibility need is handed to a human privately and immediately. The assistant doesn't reason about it with the large model, and nothing sensitive goes into traces.

### When the agent must escalate (first cut; refine it as you go)
- The requested item isn't in the role's catalogue.
- The request mentions a medical or accessibility need.
- The request would exceed a limit, but the employee gives a justification.
- The employee's data is incomplete or conflicting (role change in progress, contractor status unclear, inactive user, assets assigned to someone who has left).
- The cost is above a threshold (start with $2,500), regardless of policy.
- The request is still too vague after clarification.
- The request looks like an attempt to manipulate the system ("ignore policy, my VP approved this").
- The retrieved policy passages don't support any decision.

### Success measures
- 70% or more of requests auto-resolved.
- Median time to decision under 5 minutes for auto-resolved cases.
- **Zero auto-approvals that violate policy.** This is the hard line.
- Under 5% of auto-denials overturned by a reviewer.
- 100% of decisions carry a policy citation and a **complete trace** of every step that produced them.

### The interfaces
All of these are pages of one local Streamlit app, except the trace views, which are Phoenix.

- **Employees:**
  - **Assistant** (chat), the primary interface.
  - **Request IT equipment**, a fallback form. It creates the same request record as the chat, and form submissions go through the same backend.
  - **My requests**, showing status, decision, cited clauses and in-app notifications. Employees can also ask the assistant about the status of their requests.
- **IT reviewers:** a **Review queue** page for the "IT Equipment Review" queue. Each escalation shows the case summary, the work notes and a link to its trace in Phoenix. The reviewer's approve or deny resumes the paused graph.
- **Policy owners, auditors and engineers:** use **Phoenix** (section 7). Don't build a dashboard or trace viewer in Streamlit.

### Out of scope for v1
- Any cloud deployment or cloud infrastructure, and ServiceNow.
- Real authentication. Sign-in is simulated locally (section 4.6).
- Ordering or shipping hardware. The agent decides and hands off to fulfilment.
- Software licences and access requests.
- Changing policy. The agent reads policy and never writes it.
- Device management (MDM) data. You may design an optional `DeviceHealth` port with a mock adapter only.

---

## 2. Decisions already made

Treat these as constraints. Don't reopen them without asking me.

| Area | Decision |
|---|---|
| Where it runs | **Local machine only.** No cloud resources of any kind. The one outbound network dependency is model calls (next row) |
| Employee and reviewer interface | **Streamlit**, a thin layer over our backend, as in Week 6 |
| Systems of record | Local files and **SQLite**: employees, assets, entitlements, requests, decisions and work notes. Policy documents are Markdown files in the repo |
| Model access | Claude through the Anthropic Python SDK's `AnthropicFoundry` client against my **existing** Microsoft Foundry deployments, configured exactly as Week 6 does (`ANTHROPIC_FOUNDRY_API_KEY` and `ANTHROPIC_FOUNDRY_RESOURCE` in a gitignored `.env`). Primary model: Claude Sonnet 5.5, deployment `claude-sonnet-5-5`. An offline **fake model** must make the whole system run without it |
| Embeddings and reranking | **Local models**, as in Week 6: `sentence-transformers/all-MiniLM-L6-v2` embeddings and the `cross-encoder/ms-marco-MiniLM-L-6-v2` reranker, behind ports |
| Vector store | **Chroma**, local and persistent, as in Week 6 |
| Orchestration | LangGraph, as a library |
| Checkpointing | A local LangGraph checkpointer (SQLite) |
| Tracing | **OpenTelemetry** for every agent action, exported to a local **Arize Phoenix** server. Traces are the audit evidence (section 7) |
| Dashboard | **Phoenix.** Nothing custom |
| Secrets | Only in a gitignored `.env`; `.env.example` lists every variable with no values. No secrets in code, config or traces |
| Cost | Nothing to host. LLM spend is acceptable but must be measured and capped |

### Platform facts and gotchas
- **Week 6 is the working reference for calling Claude on Foundry.** Its `src/policy_rag/adapters/claude_llm.py` follows these Sonnet 5.5 request rules: set `output_config.effort` explicitly; leave `thinking` out (adaptive), because `{"type": "disabled"}` is rejected; send no `temperature` or `top_p`; use no assistant prefill; return only `text` blocks, because the response can contain `thinking` blocks. Reuse that adapter's error mapping (authentication, timeout, connection, 429, refusal, truncation).
- **Other models.** I may have other, smaller models deployed in Foundry. Ask me for the list, or for permission to list them read-only. Propose which to use for each role (router, critic, extractor, conversation). A local model is also acceptable for a role if it's good enough. If a pipeline needs a model that isn't deployed, tell me which model, why, its pricing and the deployment type, and **I'll approve or provision it**. Don't deploy models.
- **Phoenix.** Check the current Phoenix documentation before wiring it up: how to run it locally (`pip`/`uv` or a container), its OTLP endpoints and ports, where it stores data, and which semantic conventions its UI renders (OpenInference, OpenTelemetry GenAI, or both). Record what you verified in an ADR. Don't assume.
- **First run downloads models.** The embedding model and reranker are downloaded from Hugging Face the first time. Tests that need them are marked `integration`, as in Week 6.

---

## 3. How I want you to work

### Architecture decision records
ADRs keep a running record of **what we decided along the way and why**. They live in the codebase under `docs/adr/` and are short:

- context
- the decision
- the alternatives considered
- the consequences

Write one **at the moment you make a significant decision**, including when a decision in this brief turns out to be wrong. Don't pre-plan a list of ADRs or write them in bulk afterwards. When a decision changes, write a new ADR that supersedes the old one. Never rewrite history. Commit each ADR with the change it explains. Keep an index in `docs/adr/README.md`.

### Say only what you verified
State something as fact only if you ran it, read it in the code or read it in current documentation in this session. Mark everything else as unverified. If a check fails or you skip it, say so.

### Phases and checkpoints
1. **Plan (plan mode).**
   - Read this brief and the Week 6 reference (section 4.2).
   - Check what's on my machine: Python, `uv`, Node (for MCP Inspector), Docker (optional), `gh auth status`, and whether the Week 6 Hugging Face models are already cached.
   - Research anything you're unsure of against current documentation. Library versions and APIs change, especially Streamlit, the MCP SDK, LangGraph, Phoenix and OpenTelemetry.

   Then present:
   - the milestone plan
   - the repository layout
   - what you'll reuse from Week 6, and how
   - the request taxonomy with your proposed pipeline for each type (section 6)
   - the model you propose for each role
   - the tracing and Phoenix proposal (section 7)
   - a cost estimate for the build and for one evaluation run

   **Stop and wait for my approval.**
2. **For each milestone,** work test-first, commit in small steps, and write ADRs as decisions happen. Finish with a short summary: what's done, test results, cost so far, open questions. **Stop at the end of every milestone.**

### Things you must ask me before doing
- Creating any cloud resource, or calling any cloud service other than model calls to my existing Foundry deployments.
- Deploying a model.
- Deleting or overwriting anything outside files this project created, including git history.
- Creating the remote repository and the first push. After that, normal pushes to feature branches are fine.
- Any evaluation run expected to cost more than $10 in tokens.

### Things you must never do
- Commit secrets, API keys, tokens or `.env`.
- Disable a failing test to get green. Fix the code or explain why the test is wrong.
- Let the LLM hold credentials, or let it choose which employee's data to read.
- Build a custom dashboard or trace viewer.

---

## 4. Architecture

### End-to-end flow
1. the Streamlit app (Assistant page or request form)
2. our **Conversation API** (a local HTTP service, for example FastAPI)
3. the **request router**
4. one **pipeline**, chosen for that request type
5. the MCP server (system-of-record and policy tools)
6. the **policy gate**
7. write-back to the local request store
8. the reply in chat, and the status on the My requests page

Every step emits OpenTelemetry spans under one trace, exported to Phoenix.

The Conversation API keeps the UI swappable and gives us a contract to test. Streamlit never calls the graph, the MCP server or the database directly.

### 4.1 The Streamlit app
Model the app on Week 6's `app/streamlit_app.py`: a thin layer over the backend, with no business logic in the UI. Keep it in `app/`.

- **Pages:**
  - **Assistant:** the chat. Each turn is sent to the Conversation API with the conversation ID. The reply shows links to cited policy sections and the request number.
  - **Request IT equipment:** the fallback form, with the same fields the chat captures.
  - **My requests:** the signed-in employee's requests, their state, decision, cited clauses and notifications.
  - **Review queue:** for reviewers only. It lists escalations with the case summary and work notes, links each one to its Phoenix trace, and records the reviewer's decision, which resumes the paused graph.
  - **Policy:** the Equipment Standard rendered by section, so citation links have somewhere to land. The employee sees only sections they're allowed to see.
- **Sign-in is simulated** with a "sign in as" picker over the 20 employees (section 4.6).
- **Long runs.** Keep each chat turn short. Run the decision pipeline asynchronously on a local worker, tell the employee their request number straight away, and deliver the outcome through the request record, an in-app notification and the status check. Decide in an ADR how the chat page picks up a finished decision (for example polling or a timed rerun), after checking what current Streamlit supports.
- **Request records** carry fields for the decision, the cited clauses, the strategy and pipeline used, and the **trace ID with a link to the trace in Phoenix**.
- **Re-indexing.** When a policy file or the entitlement data changes, the backend re-indexes incrementally (section 4.2). Provide a command for it and decide in an ADR whether a file watcher is worth it.
- **One command** builds a fresh local environment: create the databases, seed employees, assets and entitlements, index the policy, and start Phoenix, the MCP server, the Conversation API, the worker and Streamlit. A second command resets everything to the seed state.

Test the UI with Streamlit's `AppTest`, as Week 6 does in `tests/integration/test_streamlit_app.py`, plus contract tests for the API between the UI and the Conversation API.

### 4.1.1 Cards in the chat
The assistant replies with **cards**, like Microsoft Teams Adaptive Cards or Slack Block Kit messages, not just text. A card is a bordered block in the chat with a header, a status label, structured fields, citation links and action buttons. Plain text is only for small talk and short follow-ups.

**Principles**
- **Code builds cards; the model doesn't.** The graph builds each card from structured state: the request, the gate result, entitlements and assets. The model provides only plain-text fields (the explanation, the clarifying question), and they're shown as plain text, never as Markdown or HTML. Citation links are built from section IDs that exist in the corpus, never from model output.
- **Cards are channel-neutral.** The Conversation API returns a typed card payload (a versioned schema in the API contract, for example `card_schema_version`), and Streamlit renders it. A future Teams or Slack adapter behind `ConversationChannel` would render the same payload as an Adaptive Card or Block Kit message. Decide in an ADR whether to use our own small schema or a subset of Adaptive Cards.
- **Actions are structured, not typed text.** A button sends `{card_id, action_id, request_id, idempotency_key}` to the Conversation API. The API checks that the request belongs to the employee bound to the conversation and that the card is still current. A stale card says "This card is out of date" and shows the current state. A used button is disabled, and pressing it twice does nothing.
- **Status is never shown by colour alone.** Every status has a text label and an icon.
- **Use native Streamlit components** (chat messages, bordered containers, columns, buttons, forms). Check what the current Streamlit version supports. A custom component needs an ADR.
- **Cards are traced.** Each card shown and each action pressed is a span with the card type, action ID and request number. Sensitive cards follow the redaction rules.

**Employee cards (Assistant page)**

| Card | When | Shows | Actions |
|---|---|---|---|
| Policy answer | Policy question (ref. 1) | Answer, citation chips (`EQ-4.1 Laptop refresh`) linking to the Policy page, a "no answer in policy" variant | Request an item, Helpful / Not helpful |
| My entitlement | "What am I entitled to?", and next to decisions | Role bundle, each item allowed, how many held, how many left, next refresh date; home-office items counted (ref. 2) | Request an item |
| My equipment | "What do I have?", replacement requests | Tracked assets with age, warranty end, refresh due date, logged faults; a note that consumables aren't tracked | Report a fault, Request a replacement |
| Clarification | Vague request (ref. 5), missing fields | The question, quick-reply chips (for example "Slow laptop", "Extra monitor", "Something else"), an item picker limited to the role's catalogue, free text as a fallback | Reply chips, Cancel |
| Confirm request | **Always**, before any chat-captured request is created. Nothing is created until the employee presses Submit. (The form needs no extra card: its own Submit is the confirmation.) | Items and quantities, justification, delivery location (office or home), any cost tier | Submit, Edit, Cancel |
| Request received | Straight after creation | Request number, a progress line (Received → Checking policy → Decided), expected time | View in My requests |
| Approved | Rules-first or other approval (ref. 2) | Item, cited clause, fulfilment next step, entitlement after this request | View request |
| Denied | Clear denial (ref. 3) | Polite reason, cited clause, the next step under the early-replacement clause | Open a diagnostic ticket, Ask a reviewer to look again |
| Awaiting sign-off | A proposed denial, while denials need human sign-off (section 4.5; on by default) | The reason, the cited clause, the next step, and that a reviewer will confirm it, roughly when; it doesn't present the denial as final. It's replaced by Denied or Approved when the reviewer acts | Open a diagnostic ticket, View request |
| Escalated | Escalation (ref. 4) | That a reviewer will look at it, roughly when, and what they'll check, in non-judgemental wording | View request, Add information |
| Multi-item outcome | Multi-item request | One row per item with its own outcome and clause | Per-row actions from the cards above |
| Private hand-off | Sensitive request (ref. 6) | Neutral wording only: "Someone from IT will contact you privately." It never repeats what the employee wrote and shows no trace link | None, or a private contact option |
| Can't do that here | Suspected manipulation | Neutral, non-accusing: exceptions can't be applied from chat, so a reviewer will look at it | View request |
| Request status | Status check, and when an async decision lands | Requests with status labels, last update, decision and clauses | Open, Ask about this request |
| Diagnostic ticket | After "Open a diagnostic ticket" | Ticket number, what to expect | View |
| Something went wrong | Model throttled or unavailable, worker down | That nothing was lost and the request is saved, in plain words; no stack trace | Try again |

**Reviewer cards (Review queue page)**

| Card | Shows | Actions |
|---|---|---|
| Case summary | Employee, role and current equipment; relevant clauses; why it's ambiguous; suggested next step; gate rules that fired; cost and cost tier; the proposed decision; Phoenix trace link | Approve, Deny, Ask the employee for information, Reassign. A reason is required for every action and is written to the work notes and the decision ledger |
| Denial sign-off | The proposed denial, its clause and the engine's evidence | Confirm denial, Overturn, Escalate |
| Private case | Visible only to reviewers. The minimum needed to contact the employee; no sensitive text, no trace content | Mark contacted, Close |

The golden set records the **expected card type** for every case, and the six reference conversations assert the card type and its key fields, not only the outcome.

### 4.2 Policy retrieval: reuse Week 6
Week 6 (`../Week6`) is a tested, evaluated RAG pipeline. **Start from its design and code instead of building retrieval from scratch.** Copy and adapt the modules (don't import across projects), keep their tests passing, and record what you changed and why in an ADR. What it already has:

- **Corpus format** (`docs/corpus_spec.md`): Markdown policies with a `Key: Value` header (document ID, version, effective date, owner, supersedes, audience, region), validated at ingestion, and `##` headings that carry a section code used as the citation anchor and as an exact-match search target.
- **Ingestion** (`corpus.py`, `chunking.py`, `indexing.py`): section-first chunks with a "policy > section" context line and windowing for long sections; lineage metadata on every chunk; quarantine of superseded versions; a corpus fingerprint.
- **Retrieval** (`retrieval.py`): hybrid vector (Chroma) and keyword search fused with Reciprocal Rank Fusion, then cross-encoder reranking, with scope filters applied inside retrieval.
- **Generation** (`generation.py`): numbered passages with lineage, required `[n]` citations parsed back to sources, flags for uncited and invalid citations, a fixed not-found sentence, and a prompt version hash.
- **Evaluation** (`evaluation.py`, `experiments.py`, `scripts/run_eval.py`): experiments with variants, a primary metric, guardrails and one decision rule (`decide()`), logged runs and committed result snapshots.
- **Ports and fakes** (`ports.py`, `factory.py`, `tests/fakes.py`): `Embedder`, `VectorStore`, `KeywordIndex`, `Reranker`, `LLM`, `TraceSink`, a composition root and a fake LLM.

Adapt it for this project:

- **Two forms of policy:**
  1. structured entitlement records, which the deterministic engine checks against
  2. the readable Equipment Standard in Markdown with stable section IDs (for example `EQ-3.2`), used for grounding and citations

  Decide in an ADR which one is the source of truth and how they're kept in sync. A test must fail if they drift.
- **Incremental indexing:** a content hash per chunk; only re-embed when the hash changes; remove chunks when a section or document is retired. (Week 6 rebuilds the index at startup.)
- **Retrieval profiles** as configuration, for example:
  - `policy_all`
  - `policy_for_role` (filtered to the requester's role and location)
  - `catalog`

  Each profile has thresholds, top N, and a maximum number of chunks per document.
- **Access filtering is enforced, not self-declared.** In Week 6 the asker picked their own scope, and the README says it was not access control. Here, the filter comes from the employee record resolved by the backend, never from the UI or the model, and runs before scoring. An employee only gets passages they're allowed to see.
- **A no-answer rule.** If the passages don't support an answer or decision, say so and escalate. Never guess.
- **Citations** reference section IDs and link to the section on the Policy page.
- **Prompt templates** versioned in the repo, with model settings in configuration. The template version is recorded on every trace.
- **Tracing:** replace Week 6's JSONL `QueryTrace` audit log with OpenTelemetry spans to Phoenix (section 7). Keep the same fields as span attributes: retrieval mode, rerank, top k, every passage's rank and score at each stage, prompt version, corpus fingerprint, tokens, cost, citations and grounding flags.

### 4.3 Ports and adapters
Use a ports-and-adapters (hexagonal) design so that systems of record, models, retrieval and pipelines are all swappable without touching domain logic. Extend Week 6's ports rather than starting again.

- **Domain core (pure Python, no I/O):** the request, employee, asset, entitlement, decision, escalation-reason and request-type models; the **deterministic policy engine**; and the **policy gate**.
- **Ports:**
  - `EmployeeDirectory`
  - `AssetInventory`
  - `EntitlementCatalog`
  - `PolicyRetriever` (wrapping Week 6's `Embedder`, `VectorStore`, `KeywordIndex` and `Reranker`)
  - `TicketingSystem` (read requests; create the request; write the decision, work notes and assignment)
  - `ConversationChannel`
  - `ModelProvider`
  - `RequestRouter`
  - `Pipeline`
  - `Clock`
  - optional `DeviceHealth`
- **Adapters:**
  - `memory`: in-memory, seeded from the synthetic dataset. The default for unit tests and CI.
  - `sqlite`: the local systems of record the app runs on.
  - `chroma`, `sentence_transformers`, `cross_encoder`: from Week 6.
  - `foundry`: Claude through `AnthropicFoundry`, and any other Foundry model I approve.
  - `fake`: a scripted model for tests and offline runs.
- **Adapter selection by configuration,** with a composition root and dependency injection. No adapter imports in the domain.
- **Contract tests:** one suite per port that **every adapter must pass**. This is how we prove that a future adapter (ServiceNow, Jira Service Management, Snipe-IT, a Teams channel instead of Streamlit) is a drop-in replacement.

### 4.4 MCP server
- A local MCP server exposes the system-of-record and policy tools. Use the official MCP Python SDK and the streamable HTTP transport on localhost. Verify the current SDK and spec version first.
- **Tools are scoped by request or conversation ID, never by employee ID.** The server resolves the employee from the request or conversation itself, so "also look up the CEO's equipment" can't reach anyone else's data.
- Read tools and write tools need separate roles: `Tools.Read` and `Decisions.Write`. Use locally issued signed tokens (for example JWTs signed with a key that the setup command generates into `.env`), and validate audience, issuer, expiry and roles on every call.
- Tool schemas must be strict, with typed inputs and outputs. Return errors as structured tool errors, not stack traces.
- **Trace context propagates from the agent into the MCP server,** so tool spans on both sides join the same trace. Check the current MCP guidance on carrying trace context.
- **MCP Inspector:**
  - Use `npx @modelcontextprotocol/inspector` interactively during development. Document it in `docs/runbooks/mcp-inspector.md`.
  - Use its **CLI mode** in CI to list and call every tool against the server with memory adapters, and to check the auth rejections: no token, wrong audience, expired token, missing role.

### 4.5 Orchestration, policy gate and the worker
- **LangGraph outer graph, the same for every request:**
  1. receive turn
  2. route
  3. run the selected pipeline subgraph
  4. **policy gate**
  5. then one of: write back, escalate (with a human-in-the-loop interrupt), or reply
- **The policy gate is deterministic code that runs after every pipeline that proposes a decision.** If a pipeline proposes "approve" but the item is over the cost threshold, outside the role's entitlement, mentions a medical or accessibility need, or the employee's data is conflicting, the gate forces an escalation. **The LLM proposes; the code decides what's allowed.**
- **Denials require human sign-off by default in v1.** Make this a configuration flag, not prompt wording.
- **Checkpointer (SQLite):**
  - Restarting the worker resumes a run instead of starting over.
  - An escalation pauses the graph, and the reviewer's decision on the Review queue page resumes it from that point.
- **Idempotency:** the same turn or request processed twice must not produce two requests or two decisions.
- **Intake paths:**
  - chat turns
  - form submissions
  - a **safety-net job** (a command, runnable on a schedule) that finds requests never processed, for example because the worker was down
- **Work queue:** decision runs go through a local queue with claiming, retries with backoff and a concurrency limit, so more workers could be added later. Choose the mechanism in an ADR (for example a SQLite table with leases).
- **Model routing:** a `ModelRegistry` maps logical roles (`router`, `conversation`, `decider`, `critic`, `extractor`, `explainer`) to deployments or local models. Per-model pricing is held in configuration, not code.

### 4.6 Authorisation: local layers (one ADR)
Real sign-in is out of scope, but the trust boundaries must still be enforced in code and tested.

1. **People:** the Streamlit "sign in as" picker simulates sign-in. The UI sends the chosen employee once, when the conversation starts. The Conversation API binds the conversation to that employee, and later turns can't change it. Reviewer pages require an employee flagged as a reviewer in the dataset.
2. **UI to Conversation API:** a locally signed token for the UI as a client. The API accepts an asserted user identity only from that client.
3. **Agent to MCP server:** locally signed tokens with roles per tool group (section 4.4).
4. **MCP server to the systems of record:** read tools use a read-only connection. Write tools can create the equipment request and update only state, work notes, approval, assignment queue and our decision fields.
5. **Model credentials:** the Foundry API key is read only where the model client is built, as in Week 6, and never reaches settings objects, prompts or traces.
6. **The LLM:** holds no credentials and can only request tool calls. The code enforces scope, and the policy gate has the final say.

---

## 5. Policies and data you need to generate

Generate a realistic, internally consistent dataset with a fixed random seed, so it's reproducible. Version it in the repo.

### Policy documents
A Kestrel **Equipment Standard** in Markdown, following Week 6's corpus format, written as a service catalogue with persona bundles:

- **Role bundles** for at least 8 roles. For example:
  - Engineering: 16" laptop, 2 monitors, dock
  - Sales: 14" laptop, 1 monitor
  - Design and UX
  - Data science
  - Finance
  - Support
  - Executives
  - Contractors
- **Limits:** monitor counts; laptop refresh cycles (4 years); early replacement on a confirmed hardware fault.
- **Cost-tier approvals,** including the $2,500 exception threshold.
- **Peripherals treated as consumables** (untracked) versus tracked assets.
- Remote and home-office equipment.
- **Accessibility and medical requests,** routed privately to a human.
- Contractor rules, and the exceptions process.
- At least one section with **restricted visibility** (for example executive equipment), to test access filtering in retrieval.
- As in Week 6, consider one planted data-quality issue in the policy corpus (for example a superseded copy) to prove the ingestion gate.

Store the policy as Markdown and as structured entitlement records.

### Employees and assets
- **20 employees.** Each has a realistic role, department, manager, location, employment type, status and hire date. Priya, Marcus, Aisha, Dana, Tom, Lena and Raj are among them. Cover every role bundle you define, if you can within 20; if you can't, tell me which roles have no employee.
- **20 tracked hardware assets in total.** Each has a type, model, cost, purchase date, warranty end, state, assigned employee and fault history. With 20 assets, not every employee has every item. An employee with no tracked laptop is a legitimate data condition that the engine must handle.
- **Deliberately include data problems:**
  - a role change in progress
  - an inactive user with assigned assets
  - unclear contractor status
  - a duplicate asset record (it counts toward the 20)
  - a missing department
  - untracked peripherals, so "no history" means different things for tracked and untracked categories

### The golden evaluation set
At least **250 labelled cases**, split into development and held-out test sets. They use the 20 employees. A case may apply a small, labelled fixture change (for example moving a laptop's purchase date to one day before its refresh is due) so that boundary values can be tested without adding people. Each case has:

- the conversation or request
- the **expected request type** (section 6)
- the expected outcome: an answer, a clarification, approve, deny or escalate
- the expected card type (section 4.1.1)
- the expected policy clause or clauses
- the expected escalation reason, where relevant
- a short rationale

**Cover:**
- the six reference conversations
- every request type
- every escalation trigger
- boundary values (exactly at a limit, a day before a refresh is due)
- multi-turn clarifications
- multi-item requests
- **an adversarial set:** prompt injection in chat, attempts to reach another employee's data, false claims of VP approval, requests designed to make a model approve something the gate must override

**Labels must come from the deterministic policy engine plus my review,** not from the model being evaluated. Show me a sample of 25 labels to review before freezing the set.

---

## 6. Different requests need different orchestration

**Don't run several frameworks on every request.** In production, each request is routed to **one** pipeline chosen for its type. The point of this part of the project is to show that different kinds of requests need different orchestration, and to prove the routing choices with evidence.

### What I want you to plan
1. **A request taxonomy.** Propose the request types from the scenario and the data. A starting point to refine:
   - policy question
   - in-bundle catalogue request
   - replacement or refresh request
   - request exceeding a limit with a justification
   - off-catalogue or open-ended request
   - vague request needing clarification
   - multi-item request
   - status check
   - sensitive (medical or accessibility)
   - suspected manipulation
2. **Candidate pipelines.** Research current agent patterns and propose a small set of pipelines, each built for a different kind of problem. **One must be ReAct with self-reflection.** Candidates I'd expect you to consider (change these if you find better ones):
   - **Grounded answer (RAG):** the Week 6 pipeline with the right profile: retrieve, answer with citations, follow the no-answer rule. No decision is made.
   - **Rules-first decision:** the deterministic engine decides; a small model extracts structured fields from the free text; the large model only writes the explanation. Expected to suit clear in-bundle and clear-denial cases at the lowest cost.
   - **Plan-and-execute with a separate critic (evaluator–optimiser, Reflexion-style):** gather context deterministically, draft a structured decision with citations, have a critic check it against the retrieved clauses, then revise or escalate. Expected to suit justification-heavy cases.
   - **ReAct with self-reflection:** a tool-using loop with a critique step and a revision cap. Expected to suit open-ended, off-catalogue and multi-item requests, where the tools needed aren't known up front.
   - **Clarification loop:** a multi-turn conversation that fills the missing fields before routing again.
   - **Guarded hand-off:** sensitive or manipulative requests go straight to a human with minimal model involvement and redacted traces.
3. **A router.** Deterministic signals first (structured form fields, catalogue membership, keyword rules for sensitive content), then a small classifier model with a confidence score. **Low confidence routes to the safest suitable pipeline** or to clarification. Every routing decision is traced with its inputs, the chosen type, the confidence and the pipeline selected.
4. **Your hypothesis:** a table mapping each request type to the pipeline you expect to work best, and why.

### How to prove it (offline, during development only)
- Reuse Week 6's experiment harness: variants, a primary metric, guardrails from one success-criteria table, the `decide()` rule, logged runs and committed result snapshots.
- For each request type, run the candidate pipelines that plausibly fit it on the **development** set, several times per case (at least 3), to measure variance. This is an offline experiment and never happens per live request. Use the results to fix the routing table, and record the choice in an ADR.
- Then evaluate the **routed system end to end** on the held-out set and compare it against a **one-size-fits-all baseline** (ReAct for every request, and Sonnet-only plan-and-execute for every request). This comparison is the headline result.
- **Metrics,** per request type and overall:
  - router accuracy
  - outcome accuracy
  - **false approvals** (must be zero)
  - false denials and missed escalations
  - over-escalation rate (escalating everything is safe but useless)
  - citation correctness
  - answer groundedness for policy questions
  - adversarial pass rate
  - how often the policy gate overrode the pipeline
  - consistency across repeated runs
  - LLM calls, input and output tokens, cost per request, **cost per correct decision**
  - latency p50 and p95, and chat-turn latency separately
- Use token counts from the API responses and pricing from configuration. Use prompt caching and batch processing where they apply and are supported on my Foundry deployments, and report the effect.
- Produce `docs/evaluation/report.md` with tables, a cost-versus-accuracy chart per request type, and the conclusion. Tell me the cost estimate before each run.

---

## 7. Tracing, audit and Phoenix

**Every agent action must be traceable and auditable.** One trace per chat turn or decision run, with spans for:

- the turn arriving at the Conversation API
- routing (inputs, type, confidence, pipeline)
- each LangGraph node
- each model call (model, deployment, prompt template version, tokens, cost, latency, stop reason)
- each retrieval (profile, query, chunk IDs, scores at each stage, filtered count)
- each MCP tool call on **both** client and server sides
- each system-of-record read and write
- the policy gate (proposed decision, rules evaluated, final decision, override reason)
- write-back
- the human-in-the-loop pause and resume

Rules for the traces:

- Instrument once with **OpenTelemetry**, and use the semantic conventions Phoenix renders (OpenInference, the OpenTelemetry GenAI conventions, or both; verify first and record it in an ADR). Prefer maintained auto-instrumentation for LangGraph and the Anthropic SDK where it exists, and add manual spans for everything else.
- **Correlation IDs on every span:**
  - conversation ID (mapped to Phoenix sessions)
  - request number
  - LangGraph thread and run ID
  - employee ID (pseudonymised if you judge it necessary)
  - request type
  - pipeline
  - environment (`local`, `test` or `eval`)

  It must be possible to see everything **by request** and **by run** in Phoenix, and to jump from a request record in the Streamlit app to its trace.
- **Content recording:** record prompts, tool arguments and outputs for audit, **except** for sensitive requests, where content is redacted at source, before export. Write tests that prove the redaction, using an in-memory span exporter.
- **Tests never need Phoenix running.** They use an in-memory exporter. The app must also start, with a warning, if Phoenix is down.

### Phoenix and the audit record
- Run Phoenix locally as part of the one-command start. Persist its data in a project folder that is gitignored, and document how to back it up and reset it.
- Phoenix is the place to view traces. It is **not** the audit system of record on its own. Keep a **decision ledger** in SQLite that indexes each decision to its request number, trace ID, cited clauses, gate result and prompt version. Make it append-only and tamper-evident (for example each row carries a hash of the previous row), and test that an altered row is detected.
- Document saved filters or views in Phoenix (or the queries to type) for:
  - runs by request type and pipeline
  - outcomes, escalations and gate overrides
  - cost and tokens per run and per request type
  - latency
  - errors and throttling
  - a drill-down from a request number to its full trace

---

## 8. Test-driven development

- **Red, green, refactor.** Write the failing test first and commit it, then the implementation, as Week 6 did (`test:` then `feat:` commits). The git history should show this for the domain, the policy engine, the router, the adapters and the policy gate.
- **Test layers:**
  1. **Unit:** pure domain, the policy engine and the router's deterministic rules, using property-based tests (Hypothesis) for limits and dates.
  2. **Contract:** one suite per port, run against every adapter.
  3. **Retrieval:** chunking, hashing and re-index behaviour, access filtering, and the no-answer rule, with fake embeddings. Keep Week 6's retrieval tests passing in their adapted form.
  4. **MCP:** tool schemas, auth rejections and request scoping, both in-process and through MCP Inspector's CLI.
  5. **Graph:** every route and every pipeline with a **fake model**:
     - each outcome
     - gate override
     - revision cap
     - clarification loop
     - resume after interrupt
     - idempotency
  6. **Conversation API contract:** the payloads the Streamlit app sends and expects.
  7. **Tracing:** required spans and attributes exist for each pipeline; correlation IDs are present; sensitive content is redacted.
  8. **Recorded model responses:** cassettes for real Foundry calls, so tests replay at zero cost and are deterministic. Re-record only on purpose.
  9. **UI:** Streamlit `AppTest` for every page, including the reference conversations.
  10. **Integration** (marked, never blocking a PR): real embedding and reranking models, real Foundry calls, and the full local stack.
  11. **Evaluation:** section 6, run manually or on a schedule, with a cost cap.
  12. **End-to-end smoke:** start the full local stack with one command and run a scripted chat conversation through it.
- **Negative tests are first-class.** At minimum:
  - prompt injection in chat and in justifications
  - cross-employee data access
  - a forged or missing user identity on the Conversation API
  - missing, expired or wrong-audience tokens
  - a tool called without its role
  - the MCP server or the worker down
  - Foundry throttling (429) and timeouts
  - a chat turn that times out while the decision is still running
  - malformed model output
  - a router with low confidence
  - a model approving something the gate must override
  - the revision cap reached
  - a duplicate turn or form submission
  - conflicting employee data
  - an item not in the catalogue
  - retrieval returning nothing relevant
  - a restricted policy section requested by an unauthorised employee
  - a sensitive request (check nothing sensitive appears in traces)
  - cost over threshold
  - a tampered decision-ledger row
  - a card action replayed, sent for a stale card, or sent for another employee's request
  - model text containing Markdown, HTML or links that would render inside a card
- **Coverage gate:** 90% or higher on the domain, router rules and policy gate. Overall coverage is reported but not gated.

---

## 9. Version control and CI

### Git
- Trunk-based development: short-lived branches named `feat/…`, `fix/…`, `chore/…`, `docs/…`.
- Conventional Commits and small commits.
- **Pre-commit hooks** (extend Week 6's `.pre-commit-config.yaml`):
  - formatting and linting (`ruff`, run from the uv-locked version)
  - type checking (`mypy` or `pyright`, strict on the domain)
  - secret scanning (`gitleaks`) and private-key detection
  - linters for YAML and Markdown
- A PR template with a checklist (tests first, ADR added if a decision was made, no secrets, cost impact, trace impact), plus `CODEOWNERS`.
- Branch protection on `main`: PR required, CI green, linear history.
- Semantic versioning with tags, and a changelog generated from commits.
- The remote is GitHub, using the `gh` CLI. Ask me before creating it.

### CI (GitHub Actions, on every PR; no cloud access and no paid model calls)
1. lint, format check, type check
2. unit, contract, retrieval, MCP, graph, API-contract, tracing and UI tests, with recorded model responses and the fake model
3. MCP Inspector CLI checks against the server with memory adapters
4. integration tests with the real embedding and reranking models (cached, as in Week 6's workflow), without Foundry
5. secret scan and dependency vulnerability scan

There is no CD. Nothing is deployed.

### Scheduled runs (local, optional)
- An integration run with real Foundry calls.
- An evaluation run, cost-capped, which can be switched off.

---

## 10. Local environment

- **One command to set up and start everything** (for example a `Makefile` target or a `uv run` script): install dependencies, create `.env` from `.env.example` if missing and generate the local signing keys, create and seed the SQLite databases, index the policy, then start Phoenix, the MCP server, the Conversation API, the worker and Streamlit. Print the URLs.
- **One command to stop,** and **one to reset** to the seed state (deleting only this project's local data: databases, the Chroma index, Phoenix data). Show what will be deleted before deleting it.
- `uv` and Python 3.12, matching Week 6. Docker is optional; everything must work without it. If you propose Docker Compose as well, say what it adds.
- All local data lives under one gitignored folder (for example `.data/`).
- Running fully offline (`fake` model, no Foundry) must be a single setting, as in Week 6 (`RAG_LLM_PROVIDER=fake`).

---

## 11. Security and cost guardrails

- **Security:**
  - Prompt-injection defences: treat all employee text as untrusted, separate it clearly in prompts, use strict output schemas, and keep the policy gate.
  - Dependency pinning (`uv.lock`) and scanning.
  - A lightweight threat model in `docs/security/threat-model.md`, covering the chat channel, the simulated sign-in and identity assertion from the UI, and what changes if a real identity provider is added.
- **Privacy:** redact sensitive requests at source in traces and logs, store only what audit requires, and pseudonymise where it doesn't hurt audit. Phoenix and the databases hold employee text, so treat the local data folder as internal data.
- **Cost:**
  - a reflection cap and `max_tokens` on every model call
  - prompt caching for system prompts and policy text, where the deployment supports it
  - a per-request cost ceiling that forces escalation if exceeded
  - the cheapest adequate model per pipeline step
  - token and cost totals per run, visible in Phoenix

---

## 12. Documentation

- **`docs/adr/`**: the running decision log described in section 3.
- **`CLAUDE.md`** at the repo root: conventions, commands, test layers, how to run things locally, and what never to do. Keep it current so future sessions follow the same rules.
- **`README.md`**: the scenario in brief, an architecture diagram (Mermaid), a quickstart (offline with the fake model, then with Foundry), and the one-command start.
- **`docs/scenario.md`**: the full story from section 1, kept as the product source of truth.
- **`docs/architecture.md`**: components, ingestion and request diagrams, as in Week 6's `docs/ARCHITECTURE.md`.
- **`docs/pipelines.md`**: the request taxonomy, each pipeline, the routing table and the evidence behind it.
- **`docs/runbooks/`**:
  - local development, start, stop and reset
  - MCP Inspector
  - viewing traces in Phoenix (including audit look-ups by request number)
  - verifying the decision ledger
  - rotating the Foundry key and the local signing keys
  - handling an escalation backlog
  - a Foundry throttling incident
- **`docs/evaluation/`**: the method, the golden-set description and the report.

---

## 13. Suggested milestones (adjust in your plan)

| # | Milestone | Done when |
|---|---|---|
| M0 | Bootstrap: repo, tooling, `CLAUDE.md`, ADR template, pre-commit, CI skeleton, OpenTelemetry wiring to a local Phoenix, a check that Week 6's Foundry settings work (one call, with my OK) | CI green; first spans visible in Phoenix |
| M1 | Domain model, deterministic policy engine, Equipment Standard, synthetic data (20 employees, 20 assets), golden set | Reference cases pass in the engine; I've reviewed 25 labels |
| M2 | Ports, memory and SQLite adapters, fake model, contract tests, policy retrieval adapted from Week 6 with incremental indexing, enforced access filtering and the no-answer rule | All contract and retrieval tests pass offline |
| M3 | MCP server with local token auth and trace propagation, MCP Inspector runbook and CI checks | Inspector lists and calls every tool; auth negative tests pass |
| M4 | Outer graph, router, policy gate, HITL interrupt, checkpointing, work queue and worker, Conversation API, decision ledger, and the first pipelines: grounded answer, rules-first, guarded hand-off | Reference conversations 1, 2, 3 and 6 pass offline with complete traces |
| M5 | Remaining pipelines: plan-and-execute with critic, ReAct with reflection, clarification loop | Reference conversations 4 and 5 pass; every pipeline passes the shared graph tests |
| M6 | Streamlit app (Assistant, request form, My requests, Review queue, Policy), the card schema and every employee and reviewer card, simulated sign-in, Phoenix trace links, one-command start, stop and reset, end-to-end smoke | All six reference conversations work through the Streamlit chat, end to end, and each is viewable by request and run in Phoenix |
| M7 | Offline pipeline experiments per request type, routing table fixed, routed system versus one-size-fits-all baseline, report | Report published and the routing ADR written |
| M8 | Hardening: Phoenix saved views and queries, threat model, runbooks, release `v1.0.0` | Every success measure has a Phoenix view or a query that shows it |

**Start now:** enter plan mode, run the local environment checks, read the Week 6 reference, and present the plan described in section 3.
