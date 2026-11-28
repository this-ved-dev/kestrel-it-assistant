# 0002. The four MCP tools, run-scoped tokens and a loopback-only server

- Status: accepted
- Date: 2026-11-28

## Context

The agent's model decides which tool to call next. If it could also choose whose record a
tool reads, a crafted request ("check Dana's laptop") could reach someone else's data.
The lab names four tools with `employee_id`, `role` and `request` arguments, so those
arguments must exist, but the model must not be the one filling them in.

## Decision

- **Four tools,** each a plain function in `mcp_server/functions.py` with its own unit
  tests, served by `mcp_server/server.py`:
  - `get_employee_info(employee_id)`
  - `get_policy_limits(role)`
  - `check_request_eligibility(employee_id, item)`
  - `flag_for_human_review(employee_id, request, reason)`
- **Tokens.** Every MCP request carries an HS256 JWT (`mcp_server/auth.py`): issuer
  `kestrel-local`, audience `kestrel-mcp`, 15-minute expiry, signed with
  `KESTREL_MCP_SIGNING_KEY`. A token that fails any check gets 401. Reading tools need
  `Tools.Read`; `flag_for_human_review` needs `Decisions.Write`.
- **Scope binding.** `McpRunTools` (`adapters/mcp_client/run_tools.py`) issues a fresh
  token per call, naming the run's employee and request. The server refuses an
  `employee_id` or `request` the token doesn't name, and a `role` that isn't that
  employee's role. A call the model asked for is signed as the agent; a call the code makes
  itself (a flag after the gate escalates) is signed as the code, with the write role only.
- **The model never fills scope.** The model-facing tools take no argument, or only
  `item` or `reason`. The code adds `employee_id`, `role` and `request` from the run. An
  unknown tool or an extra argument becomes an error observation and never reaches MCP.
- **Errors** start with a code in brackets (`[forbidden]`, `[not_found]`,
  `[invalid_argument]`, `[conflict]`, `[internal]`) and never carry a stack trace.
- **Loopback only.** The server listens on 127.0.0.1 with no option to listen elsewhere,
  and the app accepts only an `http://127.0.0.1` MCP URL (`factory.loopback_url`). In
  containers the app shares the server's network namespace (ADR 0001). `/healthz` needs no
  token and returns no data.

## Consequences

- Two layers stop a cross-employee read: the agent's code never sends another ID, and the
  server would refuse one anyway. `tests/tools/` covers both, over HTTP.
- `scripts/submission/one_tool_check.py` shows one tool end to end with no model.
- The signing key is shared by the app (which signs) and the server (which verifies). A
  multi-machine deployment would move to asymmetric keys so the server holds no signing
  key.
