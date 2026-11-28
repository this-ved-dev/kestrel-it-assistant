# 0038. Cut to a lean, production-ready core: two processes, four tools, one agent, a plain UI

- **Status:** Accepted
- **Date:** 2026-11-28
- **Milestone:** M1 (lean core)
- **Supersedes:** [0018](0018-work-queue.md), [0019](0019-decision-graph-and-review-resume.md),
  [0022](0022-card-schema.md), [0023](0023-decision-pipelines-behind-one-protocol.md),
  [0024](0024-clarification-loop.md), [0025](0025-case-summary-work-note.md),
  [0029](0029-streamlit-client.md), [0033](0033-ui-read-routes.md) and
  [0037](0037-activity-panel-replaces-phoenix.md)
- **Amends:** [0014](0014-haiku-4-5-for-router-and-extractor.md),
  [0016](0016-mcp-server-version-and-auth.md), [0020](0020-authorisation-layers.md),
  [0027](0027-react-with-self-reflection.md), [0030](0030-local-process-management.md),
  [0032](0032-react-thought-each-turn.md), [0035](0035-mvp-scope-for-the-client-demo.md) and
  [0036](0036-five-personas-and-seven-policy-documents.md)

## Context

After the first cut (ADR 0035) the owner still judged the scope too large, and asked to cut the
brief, make the UI simple with no cards, and make the code production ready, with the Week 7 lab
as the minimum bar.

Verified this session, on `feat/in-app-traces`:

- About 16,000 lines of source and 20,000 of tests.
- None of the lab's four tool names exists. The server has 16 tools, scoped by request or
  conversation ID.
- ReAct runs only for off-catalogue requests, and no "Thought" text is stored.
- The keyword guard rules alone catch 8 of 8 sensitive cases in the golden dev split, but 3 of
  5 in the test split, and 9 of 10 and 4 of 7 manipulation cases.

## Decision

The owner chose each of these:

1. **Scope: a lean core plus policy Q&A.** Keep the policy engine, gate, data, policy
   documents, retrieval with its access filter and evidence check, SQLite records and the
   decision ledger.
2. **The lab's four tool signatures**, with `employee_id`, `role` and `request` filled by the
   agent's code and hidden from the model. Each run's token names the employee and the request,
   and the server rejects any other value.
3. **Production ready means a hardened local app.** Sign-in stays simulated.
4. **Traces are a collapsed "Show steps"** with Thought, Action and Observation.
5. **Requests are entered as a sentence, then confirmed** field by field before submitting.

The target is two processes, Streamlit and the MCP server. A small service called in-process by
the UI replaces the Conversation API, both LangGraph graphs, the worker and the queue. Decisions
run synchronously. Every request goes through one ReAct agent with reflection, then the gate.

Two rules change:

- **The model's short `Thought:` line is stored and shown** in "Show steps". ADR 0037 and
  `CLAUDE.md` forbade showing thought text. Prompts, system text and thinking blocks are still
  never stored or shown, and private runs store no steps.
- **No trace viewer** is needed beyond that list. The Activity panel and the span store go.

The guard keeps a small-model call beside the keyword rules, because the rules alone miss
labelled cases. That call has no fallback to the large model. Its recall with the new prompt is
**unverified** until measured.

`PROJECT_BRIEF.md` is rewritten to this scope. The previous text is at commit `7ab845f`.

## Alternatives considered

- **Simplify only the UI:** the codebase would stay large.
- **Drop policy Q&A too:** removes Chroma and torch, but the owner wants cited answers.
- **Let the model pass `employee_id`:** the most literal reading of the lab, but a prompt
  injection could read another employee's data.
- **A form only, or a text box only:** a form drops the lab's natural-language request. A text
  box alone leaves code unable to check that the model understood the request.
- **Keep the worker and queue:** more moving parts for a single-machine app. The cost is that
  the employee waits during the run.

## Consequences

- Gone: chat and clarification, cards, the form and policy pages, the HTTP API, LangGraph, the
  worker and queue, the router, the rules-first and lookup pipelines, tracing code, most MCP
  tools, diagnostic tickets, multi-item requests, "ask for information" and "reassign" review
  actions, memory record adapters and the MCP Inspector CI job.
- Every request now costs a ReAct run. Latency of a synchronous run is **unmeasured**.
- Code changes land one pull request at a time. Until the delete step, superseded code still
  exists and runs.
- Removing tests with the code could drop safety coverage, so the delete pull request lists each
  removed safety test and its replacement.
- Real sign-in, TLS or more than one host would need a new decision.
