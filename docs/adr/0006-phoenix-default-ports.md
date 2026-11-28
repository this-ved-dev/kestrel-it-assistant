# 0006. Run Phoenix on its default ports now that the old stack is gone

- **Status:** Superseded by [0037](0037-activity-panel-replaces-phoenix.md)
- **Date:** 2026-11-27
- **Milestone:** M0
- **Supersedes:** the gRPC port in [0003](0003-phoenix-and-trace-conventions.md); everything else in 0003 stands

## Context

ADR 0003 moved Phoenix's OTLP/gRPC port from 4317 to 4327. The reason was that the previous
attempt's local Docker stack (`itreq-dev-*`), through its OpenTelemetry collector, held
ports 4317 and 4318.

On 2026-11-27 the owner asked for that stack to be removed. These were deleted:

- 8 containers
- 2 anonymous volumes (Postgres and Azurite data)
- the `itreq-dev_default` network
- 5 images: `itreq:local`, `postgres:17.7`, `azurite:3.38.0`,
  `opentelemetry-collector-contrib:0.166.0`, `aspire-dashboard:13.6.5`

Before deleting, I checked that no other container used those images.

Verified afterwards:

- Ports 4317, 4318 and 8765 are free.
- The unrelated `medrec-*` containers are still running.
- Phoenix restarted with `PHOENIX_GRPC_PORT=4317`, listens on `127.0.0.1:4317` and `:6006`,
  and kept the M0 traces in `.data/phoenix`.

## Decision

- Use Phoenix's defaults: UI and OTLP/HTTP on 6006, OTLP/gRPC on 4317.
- Our exporters use OTLP/HTTP, so gRPC is only there for tools that expect it.
- `make up` (M6) checks that these ports are free and names the process holding a port if
  one is busy, instead of silently moving to another port.

## Alternatives considered

- **Keep 4327:** harmless, but it's a non-default port whose reason no longer exists.

## Consequences

- `.env.example` and `CLAUDE.md` now show 4317.
- The MCP server can use port 8765 as planned.
