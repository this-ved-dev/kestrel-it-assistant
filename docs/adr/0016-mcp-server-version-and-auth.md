# 0016. MCP server: SDK 2.3.0 on streamable HTTP, local HS256 tokens, scope from records

- **Status:** Accepted;
  amended by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M3

## Context

Brief section 4.4 asks for the system-of-record and policy tools behind an MCP server, with
these properties:

- tools scoped by request or conversation, never by an employee ID the model could choose
- token auth with audience, issuer, expiry and role checks on every call
- strict typed inputs and outputs, and structured errors
- read-only access for read tools
- trace context that crosses the boundary

The server must be checkable with the official MCP Inspector in CI. Everything stays local
(no identity provider, no cloud).

## Decision

**Version.**

- `mcp` 2.3.0 (Python SDK v2, `MCPServer`), protocol revision `2026-07-28`, streamable HTTP
  at `http://127.0.0.1:8765/mcp`.
- The server binds 127.0.0.1 only, and there is no flag to change that.
- The 2026-07-28 protocol is stateless. A raw request must carry the `MCP-Protocol-Version`
  and `Mcp-Method` headers, plus a `_meta` envelope with
  `io.modelcontextprotocol/protocolVersion` and `clientCapabilities`; the SDK client and
  the Inspector send these.

**Auth.**

- Tokens are local HS256 JWTs (PyJWT 2.15.1), signed with `KESTREL_MCP_SIGNING_KEY`: at
  least 32 random bytes, generated into `.env` by `scripts/keys.py` and never printed.
- Claims:
  - `iss=kestrel-local` and `aud=kestrel-mcp`
  - `sub` (the caller, such as `kestrel-agent`)
  - `exp` (15 minutes by default), `iat` and `jti`
  - `roles`, a subset of `Tools.Read` and `Decisions.Write`
- The SDK's `TokenVerifier` checks the signature, algorithm, issuer, audience and expiry
  on every HTTP request. A failure is a 401.
- Each tool checks its own role. That failure is a tool error: `[forbidden] This tool
  needs the … role.`, with no data.
- Roles split by tool: read tools need `Tools.Read`, write tools `Decisions.Write`. The
  agent asks for only the role a step needs.

**Scope.**

- Conversation tools take a `conversation_id` and resolve its employee from the binding
  that the Conversation API makes (M4; `--demo-data` binds two for checks). Request tools
  take a `request_number` and use the request's employee. No input or output schema has
  an employee ID.
- Another employee's request or asset gets the same `[not_found]` as a missing one, so
  nothing can be probed.
- Policy search builds its access filter from the HR record (ADR 0010), as before.

**Records.**

- Read tools open a read-only view (`mode=ro` on SQLite); write tools open a view that can
  change requests only.
- Each call opens its own connection, because the SDK runs sync tools on worker threads.
- The retriever's directory reads through the same per-call views.

**Schemas.**

- Inputs and outputs are Pydantic models with `extra="forbid"`, so every object has
  `additionalProperties: false`, including nested `$defs`. Outputs are always structured
  (`structured_output=True`).
- The SDK's argument models silently drop arguments a tool doesn't declare. Verified in
  2.3.0: `FuncMetadata.arg_model` is a plain `ArgModelBase`. So `build_tools` replaces
  each tool's argument model with an `extra="forbid"` subclass and regenerates its
  schema. A test fails if any input object allows extra keys.
- `search_policy`'s `profile` is an enum of the configured retrieval profiles.

**Errors.** Tool errors start with a code in brackets: `unknown_conversation`, `not_found`,
`forbidden`, `invalid_argument` or `conflict`. An unexpected exception shows only the SDK's
generic "Error executing tool X", never a traceback.

**Tracing.**

- The SDK's own server span (`tools/call <tool>`) is parented from `_meta.traceparent`.
  The tools add `openinference.span.kind=TOOL`, `tool.name`, `session.id`,
  `kestrel.request_number`, `kestrel.mcp.client`, `kestrel.mcp.error_code` and the
  content, with a `records.read` or `records.write` child span.
- `record_decision` takes the decision's trace ID from that context, never from an
  argument.
- Content is left off both sides when the caller sets `_meta["kestrel/sensitive"]` or the
  request is a sensitive one.
- The server traces to Phoenix project `kestrel-<KESTREL_ENV>`. On SIGTERM it flushes
  before exiting.

**Client.** `McpToolGateway` (behind the `ToolGateway` port):

- mints a fresh token per call
- opens its own `mcp.call <tool>` client span
- raises a coded `ToolCallError`. A 401 or 403 is `unauthorized`; a server it can't reach
  is `unavailable`.

## Verified (2026-11-27)

- **Offline suite:** 88 tests in `tests/mcp`, against a real server on a free localhost
  port.
- **One trace:** the agent span is the ancestor of our client span, the SDK client span,
  the SDK server span and the records span.
- **Decisions:** a decision carries the agent's trace ID.
- **Redaction:** sensitive calls have no content on any span.
- **Strict inputs:** an extra `employee_id` argument is refused.
- **Inspector:** `scripts/inspector_check.py` drives Inspector 2.17.0's CLI. 21 of 21
  checks passed:
  - `tools/list --strict`
  - every tool called once with only its role
  - a missing role refused both ways
  - HTTP 401 and Inspector exit 3 for no token, malformed, expired, wrong audience and
    wrong issuer
- **Phoenix:** one call through `McpToolGateway` to a server process produced one trace of
  9 spans across both processes.
  - Before the SIGTERM fix, only the 5 client spans arrived. uvicorn 0.54.0 re-raises the
    captured SIGTERM after shutdown (`Server.capture_signals`), which killed the process
    before the batch exporter flushed.
- **Unverified:** the Inspector web UI; only the CLI was used.

## Alternatives considered

- **An identity provider (Entra ID, Keycloak) issuing the tokens.** Brief section 4.4
  allows local tokens, and an IdP would mean a cloud resource or another local stack. The
  verifier is one class behind the SDK's `TokenVerifier`, so it can be swapped later.
- **RS256 or EdDSA with a key pair.** Worth having once more than one party issues or
  verifies tokens. Here one process does both, and HS256 with a 32-byte key is enough.
- **The SDK's input schemas as they are.** They accept and drop unknown arguments. A model
  that sends `employee_id` would get no error, and a test could never show the field is
  refused.
- **stdio transport.** It can't carry bearer tokens or HTTP-level rejections, which the
  brief's auth checks need.

## Consequences

- The agent (M4) calls tools only through `McpToolGateway`, filling scope IDs from the
  graph state. The model never sees or picks one.
- **Rotating the signing key** invalidates every live token. Tokens last 15 minutes, so a
  rotation only means minting again.
- **The strict-schema patch** depends on SDK internals (`FuncMetadata.arg_model`). A test
  fails if any input object loses `additionalProperties: false`, so an SDK upgrade that
  breaks it shows up in CI.
- **Each gateway call takes three round trips** (`server/discover`, `tools/call`,
  `tools/list`), because it opens a fresh client per call. If M4's latency budget needs
  it, a long-lived client per graph run is the fix.
- **CI** runs the Inspector check on Node 24, Inspector 2.17.0's declared range. It is
  free and needs no secrets.

## Follow-up (2026-11-27, M4): `check_policy` runs the engine in the server

- **Problem:** the rules-first pipeline needs the policy engine's evaluation, and the gate
  needs it exactly. The read views leave out fields the engine checks (serial numbers for
  duplicate assets, end and hire dates). An engine run on views in the graph would skip
  the asset-conflict and leaver checks without any error.
- **Decision:** a fourteenth tool, `check_policy(request_number)` (read, `Tools.Read`,
  `records.reading()`), runs `evaluate` on the requester's full records with the server's
  clock and returns every line and rule it evaluated. `orchestration/policy_check.py`
  rebuilds the identical `Evaluation` for the gate, and refuses output that doesn't fit
  the catalogue.
- **Verified:**
  - the rebuilt evaluation equals the engine's for approve, deny, fault replacement,
    off-catalogue, over-limit, multi-item, inactive-employee and signal cases
  - on the live server it equals `evaluate` run directly on the records, and it changes
    nothing
  - Inspector: 22/22 locally
- **Signals** (sensitive, manipulation) aren't passed to the tool. The gate applies them,
  and flagged requests go to the guarded hand-off anyway.

## Follow-up (2026-11-27, M4): reviewers act through `record_review`

- **Problem:** HITL resume needs a reviewer to sign off a denial or decide an escalation.
  That is a person's action, not the agent's. Passing the reviewer's employee ID as an
  argument would break the rule that tools never take one, and would let any
  `Decisions.Write` holder act as any reviewer.
- **Decision:**
  - A third role, `Reviews.Write`, and a fifteenth tool, `record_review(request_number,
    action, note)`.
  - The reviewer is the token's subject. The API mints that token (M4 slice 5) only after
    checking the person signed in is a reviewer.
  - The server checks again: the subject must be an active reviewer and not the
    requester.
  - Transitions: awaiting sign-off takes `sign_off` (denied) or `approve` (overturned);
    escalated takes `approve` or `deny`. Anything else is `conflict` or
    `invalid_argument`.
  - Repeating the same review is a no-op. Each review adds a work note authored by the
    reviewer.
  - `TOOL_ROLES` maps every tool to the role it needs, for the tests and the Inspector
    plan.
- **Verified:**
  - sign-off, overturn and both escalation decisions
  - the idempotent repeat
  - refusals for an undecided or approved request, a non-reviewer, an unknown subject,
    self-review, the wrong role and an unknown action
  - Inspector: 24/24 locally, including a review by `KES-1004` and a refused non-reviewer
