# 0033. Serve My requests, the Review queue and Policy from scoped read routes

- **Status:** Superseded by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-28
- **Milestone:** M6

## Context

The Streamlit pages My requests, Review queue and Policy (ADR 0029) read only through the
Conversation API, which had no routes for them. The brief requires that an employee sees
only their own requests and only the policy sections they may see (sections 4.1 and 4.2),
and that a private case shows a reviewer only the minimum needed to contact the employee.
Work notes are partly written by the model (ADR 0025), so they are untrusted text.

## Decision

Four read routes, added in PR #40, each with its own `api.<route>` root span:

- `GET /v1/conversations/{id}/requests`: the bound employee's requests, newest first, each
  with the same card as `GET …/requests/{n}`. It goes through the MCP tools
  `list_my_requests` and `get_my_request`, so the MCP server enforces the scope.
- `GET /v1/reviewer-sessions/{id}/queue`: requests that are escalated or awaiting
  sign-off, oldest first. It needs an active reviewer (otherwise 403). No MCP tool lists
  across employees, so `factory.build_service` gives the API a read-only listing by
  status (through `records.reading()`). Each item's data then comes from the MCP tool
  `get_request_context`. Work notes are returned verbatim with `format: "text"`. `actions`
  lists exactly what `POST …/review` accepts at that moment. A private case returns only
  the employee's ID, name and office and the private hand-off card: no summary, notes,
  equipment or trace link.
- `GET /v1/conversations/{id}/policy` and `…/policy/{section_id}`: sections filtered by
  `policy_all`'s access filter, built from the bound employee's HR record (ADR 0010), the
  same filter retrieval uses. A restricted section returns the same 404 as a missing one
  (same status, body and content type).

The card schema stays at version "1". Reviewer card kinds are a `review_kind` string
until `CardType` gains reviewer types.

## Alternatives considered

- **A `list_review_queue` MCP tool:** this would keep every record read behind MCP. It
  was deferred, because the MCP server was out of scope for that slice. It is the cleaner
  end state.
- **Filter Policy by a request parameter:** rejected. Visibility must come only from the
  HR record, and a parameter would let the client widen it.

## Consequences

- The UI never needs an employee ID after sign-in, and cannot widen what it sees.
- The brief's private-case actions ("Mark contacted", "Close") are not supported yet,
  because `record_review` offers only approve and deny. They are planned for M6.
- A reviewer opens the Policy page through a conversation; there is no reviewer-session
  Policy route.
- Unverified: queue latency with many items, because each item is one MCP call.
