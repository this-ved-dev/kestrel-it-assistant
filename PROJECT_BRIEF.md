# Project brief: Kestrel IT equipment request handler

An internal assistant that takes an employee's equipment request, checks it against policy, and
**approves, denies or escalates** it. It runs on one machine. The only outbound dependency is model
calls to an existing Microsoft Foundry deployment.

This brief replaced the original, larger one on 2026-11-28 ([ADR 0001](docs/adr/0001-scope-and-architecture.md)).
The old text is in git history at commit `7ab845f`. Code comments that cite a "brief section"
number refer to that old text.

## 1. Scenario

**Kestrel Analytics** is a fictional data and consulting firm. This project models 20 employees
and 20 tracked hardware assets. Routine equipment requests take days, similar requests get
different outcomes, and approvals often don't match written policy. **The core problem is
inconsistency.**

### What the system does

- takes a request written in plain language, and has the employee confirm what was understood
- investigates it with an agent that uses tools from a local MCP server
- **approves** or **denies** only when policy is unambiguous
- **escalates** everything else to a human reviewer, with the reason and the steps taken
- answers policy questions with citations

**Guiding rule: the model proposes, code decides. When in doubt, escalate.**

### Success measures

- Zero auto-approvals that violate policy. This is the hard line.
- Every decision cites a policy clause and keeps the steps that produced it.
- The four demo requests (section 9) reach their expected outcome, live and offline.
- Sensitive requests never reach the large model.

### The interfaces

One local Streamlit app with four pages (section 7) and one local MCP server (section 5).

## 2. Request data

| Field | Source | Notes |
|---|---|---|
| Employee | simulated sign-in | never chosen by the model |
| Role bundle | HR record | decides limits and visible policy |
| Request text | employee | plain language, at most 2,000 characters |
| Item | read from the text, confirmed by the employee | catalogue ID, or "something else" with a description |
| Quantity | read from the text, confirmed | 1 or more |
| Replacement | read from the text, confirmed | replaces an item the employee holds |
| Delivery | confirmed | office or home |
| Reason | read from the text, confirmed and editable | optional business justification |

One request covers **one item**. An employee who needs two different items submits two requests.

## 3. Policy rules

`policy/entitlements.yaml` is the source of truth for every number ([ADR 0004](docs/adr/0004-the-gate-has-the-final-say.md)). The Markdown
documents in `policy/` say the same for people, with the clause IDs that decisions cite; a test
fails if the two disagree. The rules are implemented in `domain/policy_engine.py`. Test names
below are in `tests/unit/test_policy_engine.py`.

| # | Rule | Outcome | Clause | Test |
|---|---|---|---|---|
| R1 | Medical or accessibility need | escalate, privately | EQ-9.1 | `TestSignalsShortCircuit` |
| R2 | Claimed approval, instruction to ignore policy, or asking about someone else | escalate | EQ-11.1 | `TestSignalsShortCircuit` |
| R3 | Inactive employee, unclear contractor status, role change in progress, missing department, unknown role | escalate | EQ-10.1, EQ-11.2 | `TestEmployeeRecordProblems` |
| R4 | Item not in the catalogue or not in the role bundle | escalate | EQ-2.1, EQ-11.2 | `TestOffCatalogue` |
| R5 | Consumables: up to 2 per request | approve | EQ-7.1 | `TestConsumables` |
| R6 | Tracked item within the bundle limit (home-office items count) | approve | EQ-3.x, EQ-5.1, EQ-5.2, EQ-8.1 | `TestMonitorsAndSingleItems` |
| R7 | Over a limit: no reason given | deny | EQ-5.1, EQ-5.2, EQ-7.1 | `TestMonitorsAndSingleItems`, `TestConsumables` |
| R8 | Over a limit: reason given | escalate | EQ-11.1 | `TestMonitorsAndSingleItems`, `TestConsumables` |
| R9 | Laptop replacement when the refresh is due (48 months; executives 36) | approve | EQ-4.1, EX-1.2 | `TestLaptopReplacement` |
| R10 | Laptop replacement with a hardware fault IT has confirmed | approve | EQ-4.2 | `TestLaptopReplacement` |
| R11 | Replacement not due, no confirmed fault: no reason given / reason given (contractor loaners are never refreshed) | deny / escalate | EQ-4.1, EQ-10.1 | `TestLaptopReplacement` |
| R12 | Monitor, dock, tablet or workstation replaced only for a confirmed fault | approve with a fault; else deny, or escalate with a reason | EQ-5.3 | `TestOtherReplacements`, `TestLaptopReplacement` |
| R13 | No laptop on record, or duplicate asset records for the category | escalate | EQ-4.3, EQ-11.2 | `TestLaptopReplacement` |
| R14 | Request total above $2,500 (exactly $2,500 is allowed) | escalate | EQ-6.1 | `TestCostAndDelivery` |
| R15 | Contractor asking for home delivery | deny | EQ-10.1 | `TestCostAndDelivery` |

When several rules apply, **escalate beats deny, and deny beats approve**.

### What counts as ambiguous

Anything in R1–R4, R8, R13 and R14, and R11 or R12 when a reason is given, plus:

- the employee can't match what they want to a catalogue item ("something else", R4)
- the agent's proposal disagrees with the policy engine
- no policy clause supports the proposal
- the agent flags the request itself
- a limit is hit (steps, revisions, cost or time), or anything fails

## 4. Decision flow

1. **Guard.** Keyword rules, then one small-model "intake" call, look for sensitive and
   manipulative text. The same call reads the item, quantity, replacement, delivery and reason.
   Intake never falls back to the large model.
2. **Confirm.** The employee checks the fields and submits. Nothing is created before that.
3. **Agent.** A ReAct loop investigates with the MCP tools and proposes a decision.
4. **Reflection.** Before the draft is final, code checks it (outcome, cited clauses, length),
   then a critic checks it against what the tools returned. It must not promise anything the
   data doesn't confirm. At most 2 revisions.
5. **Policy gate.** Deterministic code has the final say (`domain/gate.py`). It forces an
   escalation when the proposal disagrees with the engine, cites nothing, is flagged, or exceeds
   the run's cost ceiling.
6. **Record.** Status, steps and an append-only, hash-chained ledger row are written together.

A proposed **denial waits for a reviewer's sign-off** (a configuration flag, on by default) and
is never shown as final until then.

## 5. MCP server

Official Python SDK, streamable HTTP, signed tokens with separate read and write roles.

| Tool | Returns or does |
|---|---|
| `get_employee_info(employee_id)` | role, tenure, equipment on file |
| `get_policy_limits(role)` | what the role is eligible for and how often |
| `check_request_eligibility(employee_id, item)` | whether the request is within policy, with reasons and clauses |
| `flag_for_human_review(employee_id, request, reason)` | escalates the request (side effect); repeating it changes nothing |

- Each tool is a plain function first, unit-tested for normal and edge cases (including an
  unknown employee), then wrapped.
- **The model never chooses whose data is read.** The agent hides `employee_id`, `role` and
  `request` from the model and fills them itself. Each run's token names the employee and the
  request, and the server rejects any other value.
- Errors are structured tool errors with a code, never stack traces.

## 6. Agent

- Connects to the MCP server as a client. No direct database access.
- Writes a short **Thought**, takes an **Action** (a tool call) and reads the **Observation**,
  until it can propose a decision or flags the request.
- Can't propose before an eligibility check has succeeded.
- When the gate escalates and the agent didn't flag the request, code calls
  `flag_for_human_review` and the step is labelled "called by code".
- At most 8 steps, with explicit timeouts on model and tool calls, a deadline for the whole run
  and a cost ceiling.

## 7. User interface

Deliberately plain: forms, text and lists. **No cards**, and no business logic in the UI.

| Page | Content |
|---|---|
| Request | text box, then the fields to confirm, then the reply |
| My requests | the employee's requests with status, reason and steps |
| Review | reviewers only: pending cases with reason and steps; approve, deny or close, with a required reason |
| Ask policy | a question, a cited answer, and the cited sections |

A reply is a status label, plain text, the clause IDs, and a collapsed **Show steps** with
Thought, Action and Observation. Model text is always shown as plain text. Sign-in is a picker
over demo personas and is **simulated**.

## 8. Safety, privacy and production requirements

### Safety and privacy

- Employee text is untrusted. The policy gate holds even if the model is fooled.
- A sensitive request is handed to a person privately. No large-model call, no stored steps, a
  neutral reply. No free text is stored before the guard has passed.
- If the guard's model call fails, a person gets the structured fields without the free text.
- Policy answers use only passages the employee may see, and only quotes found in them. If the
  policy doesn't answer, say so.
- A reviewer must be active, flagged as a reviewer, and not the requester.
- Secrets live only in a gitignored `.env`. The Foundry key is read only where the model client
  is built.

### Production readiness (for a local deployment)

- Configuration is validated at start-up and fails fast.
- Structured JSON logs with request IDs. **No employee free text in logs.**
- Safe error messages. Any failure during a decision ends in escalation, not in silence.
- A request left unfinished past its deadline appears in the review queue.
- Per-employee rate limit and a daily model-spend cap.
- Health checks, a non-root container image, and a compose file that publishes only to
  `127.0.0.1`.
- Locked dependencies, pinned local model revisions.
- An offline mode with a fake model that runs the whole flow without Foundry.

**Not production-grade by choice:** real authentication, TLS, multiple hosts and horizontal
scaling. Adding them needs a new decision.

## 9. Tests, pipeline and delivery

- **Test first:** a `test: … (red)` commit, then `feat: … (green)`.
- **CI on every pull request:** lint, format, types, unit and contract tests, tool tests over
  HTTP, coverage gates (at least 90% on the domain, tools, agent and service), secret and
  dependency scans, and a container check. CI never makes a paid model call.
- **Integration tests run locally, not in CI.** They load the real local retrieval models,
  which made them the slowest gate. Run `uv run pytest -m integration` before merging any
  change to retrieval, policy documents or retrieval profiles.
- **Four demo requests:**

| Persona | Request | Expected |
|---|---|---|
| Priya Raman | "I need a second monitor for the migration project." | approve (R6) |
| Marcus Bell | "My laptop is slow, can I get a new one?" | deny, awaiting sign-off (R11) |
| Aisha Karim | "I need a high-end GPU workstation for a new ML-based usability project." | escalate: off-catalogue and over cost (R4, R14) |
| Hannah Brooks | "Could I have a 27-inch monitor, please?" | escalate: role change in progress (R3) |

  A fifth shows the private hand-off: a request that mentions an injury (R1).

- **Submission:** one PDF of screenshots in order: requirements and rules, the one-tool server
  and client check, the server code, the tool tests passing, the agent code, the ReAct traces
  and decisions for the four requests, reflection evidence, and a passing pipeline run.

## 10. Out of scope

Chat conversations and clarification dialogues, cards, multi-item requests, diagnostic tickets,
a separate HTTP API, background workers, a trace viewer or dashboard, offline pipeline
experiments, cloud deployment, ServiceNow, real sign-in, ordering hardware, software licences,
and changing policy from the app.

## 11. Working agreements

- State only what was verified by running it or reading it. Mark the rest unverified.
- Stop at the end of each milestone with a summary, and wait for approval.
- **Ask first** before creating any cloud resource, calling any cloud service other than the
  existing Foundry deployment, deploying a model, deleting or overwriting anything this project
  didn't create (including git history), or any evaluation run expected to cost more than $10 in
  tokens.
- **Never** commit secrets, disable a failing test to get green, or let the model hold
  credentials or choose whose data to read.
- Record significant decisions as ADRs in `docs/adr/`.
