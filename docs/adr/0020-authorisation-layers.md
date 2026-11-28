# 0020. Authorisation layers: who may call, who the employee is, and what each layer checks

- **Status:** Accepted;
  amended by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M4

## Context

- Real sign-in is out of scope, but brief section 4.6 requires the trust boundaries to be
  enforced in code and tested:
  1. people (the "sign in as" picker)
  2. UI to Conversation API
  3. agent to MCP server
  4. MCP server to the systems of record
- The LLM must never hold credentials or choose whose data it reads.

## Decision

1. **People.**
   - The UI asserts an employee only when a conversation starts
     (`POST /v1/conversations`) or a reviewer session starts
     (`POST /v1/reviewer-sessions`).
   - The API binds the conversation through `ConversationDirectory.bind`, and a binding
     can never change.
   - Turns, Submit and request views carry no employee ID. Request bodies refuse extra
     fields (422), and the API resolves the employee from the binding each time.
   - A reviewer session is refused (403) unless the person is flagged `is_reviewer` and
     active on the clock's date.
   - Reviewer sessions are process-local for now; the UI session comes in M6.
2. **UI to API.**
   - Every route needs a client token: HS256 JWT, issuer `kestrel-local`, audience
     `kestrel-api`, subject = the client, 15-minute lifetime.
   - Only `kestrel-ui` is accepted. Anything else is 401: no token, the wrong audience
     (an MCP token), an unknown client or an expired token.
   - Client tokens use the same local signing key as MCP tokens. The audiences differ, so
     neither kind of token works at the other server.
3. **Agent to MCP** (ADR 0016 and its follow-ups):
   - the agent's tokens have subject `kestrel-agent` with `Tools.Read` and
     `Decisions.Write`
   - a reviewer's action goes through a `Reviews.Write` token whose subject is that
     reviewer (`build_reviewer_tools`)
   - the API mints one only after checking the reviewer session, and the server checks
     again (reviewer, not the requester, a valid transition)
   - tokens are signed per call and never stored in graph state or spans
4. **MCP server to records** (ADR 0016): read tools use a read-only connection, and write
   tools change only the allowed fields.
5. **Models:**
   - The Foundry key is read only in `factory.build_model_provider`.
   - Tool schemas have no employee-ID fields.
   - The policy gate has the final say on every decision.

- **Errors map to status codes:**
  - unknown conversation, employee, reviewer session or request: 404
  - someone else's request: 404, as at the MCP server
  - a review the server refuses: 403, 409 or 422, from its tool error code
  - a failed tool during a turn: 503, with the "Something went wrong" card
- **Tracing:**
  - FastAPI 0.165's native telemetry is turned off. Its HTTP span starts from a fresh
    context (the W3C propagator's default), so it can't carry the conversation's
    correlation. Its logs record validation failures, which can echo the request body.
  - Each handler's `api.<route>` span is the root, correlated with the conversation.

## Verified (2026-11-27)

- `tests/api/test_api_auth.py`:
  - all six routes refuse no token
  - an MCP token, an unknown client and an expired token are refused
  - an unknown employee or conversation is 404
  - a turn that names an employee is 422
  - someone else's request is 404
  - a non-reviewer gets no reviewer session, and an unknown session is 404
  - a refused review is 409
  - the same `turn_id` twice is processed once
- FastAPI's telemetry options and span attributes were read in the installed source
  (`fastapi/telemetry/_api.py`, `_asgi.py`). Its spans record method, route, path and
  status, never bodies.

## Alternatives considered

- **A separate signing key for client tokens.** Deferred. It would add a second secret
  to `.env`, and the audience split already stops reuse. Rotate both together
  (key-rotation runbook in M8).
- **Asserting the employee on every request** (a header). Rejected. It would let a turn
  change who it speaks for, which layer 1 forbids.
- **Keeping FastAPI's spans and correlating them from outside.** Rejected, for the
  fresh-context reason above.

## Consequences

- The M6 UI holds a client token, calls the API with it, and keeps the
  `conversation_id` and reviewer `session_id` it gets back.
- A restarted API loses its reviewer sessions; the reviewer opens the queue again.
