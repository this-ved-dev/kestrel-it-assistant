# Runbook: the MCP server and the MCP Inspector

The MCP server exposes Kestrel's records and policy as 13 tools (ADR 0016). This runbook
covers starting it, getting a token, and checking it with the official MCP Inspector.

## The automated check (what CI runs)

```bash
uv run python scripts/inspector_check.py
```

- **What it does:**
  - Starts the server on a free localhost port, with memory records, memory vectors, the
    fake model, a throwaway data dir and a throwaway signing key. It never reads `.env` or
    `.data/`.
  - Lists the tools with `--strict`, calls each tool once with only the role it needs,
    and checks that a missing role is refused both ways.
  - Checks that no token, a malformed token, an expired token, a wrong audience and a
    wrong issuer each get HTTP 401.
- **Output:** one line per check, plus `.data/inspector/report.json` and
  `.data/inspector/server.log`. It exits 1 if any check fails.
- **Needs:** Node and npx. Inspector 2.17.0 declares Node `^22.23.4 || ^24.22.1 ||
  >=26.12.1`. CI uses Node 24. Verified on 2026-11-27: Node 26.10 is outside that range,
  but all 21 checks passed on it locally.
- **Cost:** free. No model calls and no cloud.
- **Tracing:** if Phoenix is running locally, the check's server traces to project
  `kestrel-test`, so its calls never mix with `kestrel-local`.

## Running the server by hand

```bash
# Real local data (.data/kestrel.db), Phoenix tracing if it is running:
uv run python -m kestrel.mcp_server                  # http://127.0.0.1:8765/mcp

# Demo data instead (two bound conversations, one request each); memory records only:
KESTREL_RECORDS=memory KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake \
KESTREL_AS_OF=2026-11-27 uv run python -m kestrel.mcp_server --demo-data
```

- It listens on 127.0.0.1 only. There is no option to listen anywhere else.
- It needs `KESTREL_MCP_SIGNING_KEY` in `.env`. Generate the key once with
  `uv run python scripts/keys.py`; it never prints the key.
- With `--demo-data` it prints the conversation IDs (`conv-demo-kes1001`,
  `conv-demo-kes1020`) and request numbers it created.
- If Phoenix is reachable, spans go to project `kestrel-<KESTREL_ENV>` (`kestrel-local` by
  default). Otherwise it warns and starts anyway. On Ctrl-C or SIGTERM it flushes its spans
  and prints `Kestrel MCP server stopped`.

## Getting a token

```bash
uv run python scripts/mcp_token.py --role Tools.Read                       # read tools
uv run python scripts/mcp_token.py --role Tools.Read --role Decisions.Write   # every tool
```

Tokens last 15 minutes (`--ttl-minutes` to change). The script prints only the token. Don't
paste one anywhere it would be stored.

## Inspector CLI by hand

Keep the Inspector's state out of `~/.mcp-inspector`:

```bash
export MCP_CATALOG_PATH=$PWD/.data/inspector/catalog.json
export MCP_CLIENT_CONFIG_PATH=$PWD/.data/inspector/clients.json
TOKEN=$(uv run python scripts/mcp_token.py --role Tools.Read)

npx -y @modelcontextprotocol/inspector@2.17.0 --cli http://127.0.0.1:8765/mcp \
  --transport http --stored-auth-only --format json \
  --header "Authorization: Bearer $TOKEN" --method tools/list --strict

npx -y @modelcontextprotocol/inspector@2.17.0 --cli http://127.0.0.1:8765/mcp \
  --transport http --stored-auth-only --format json \
  --header "Authorization: Bearer $TOKEN" --method tools/call \
  --tool-name get_my_profile --tool-args-json '{"conversation_id":"conv-demo-kes1001"}'
```

`--stored-auth-only` stops the Inspector from starting an interactive OAuth flow when the
server answers 401.

The Inspector's web UI (`npx @modelcontextprotocol/inspector@2.17.0` with no `--cli`) is
**unverified** here. I have used only the CLI.

## Reading the results

| You see | Meaning |
|---|---|
| Inspector exits 3, server answers HTTP 401 | Token missing, malformed, expired, or for another audience or issuer |
| `isError: true`, text `[forbidden] This tool needs the … role.` | Valid token without the tool's role |
| `[unknown_conversation]` | The conversation isn't bound to an employee (the Conversation API binds it in M4; `--demo-data` binds two) |
| `[not_found]` | No such request or asset, **or one that belongs to someone else**: the two look the same on purpose |
| `[invalid_argument]`, `[conflict]` | Bad input; an idempotency key or decision clash |
| `Error executing tool X` with no code | An unexpected server error. The traceback is in the server's output (`server.log` for the check) |
| HTTP 400 from a hand-made request | The 2026-07-28 protocol needs `MCP-Protocol-Version` and `Mcp-Method` headers and a `_meta` envelope with `io.modelcontextprotocol/protocolVersion` and `clientCapabilities`. The SDK client and the Inspector send them for you |

## Tracing

Every call shows up in Phoenix (project `kestrel-local` for a hand-run server by default):

- the SDK's `tools/call <tool>` server span, with `openinference.span.kind=TOOL`,
  `session.id` (the conversation) and `kestrel.request_number`
- a `records.read` or `records.write` child span

When the agent calls through `McpToolGateway`, these join the agent's trace through
`_meta.traceparent`. Sensitive calls carry `kestrel.content_redacted=true` and no content.
