# Kestrel IT Equipment Assistant (local edition)

An IT equipment assistant for Kestrel Analytics, a fictional 1,400-person firm. Employees chat
with it in a local Streamlit app. It answers policy questions with citations, captures
equipment requests, and approves, denies or escalates them to a human reviewer. It decides
only when policy is unambiguous. Every decision cites a policy clause and has a complete
OpenTelemetry trace in a local Arize Phoenix.

> **Status: M0 (bootstrap).** Tooling, CI, telemetry wiring to Phoenix, and a verified
> Foundry and prompt-caching check exist. The domain, pipelines and app come in M1–M6
> (see `docs/adr/` for decisions so far).

## Quick start (so far)

```bash
uv sync
cp .env.example .env          # fill in ANTHROPIC_FOUNDRY_API_KEY and ANTHROPIC_FOUNDRY_RESOURCE
uv run pytest -m "not integration and not foundry"
```

Commands, conventions and test markers are in [CLAUDE.md](CLAUDE.md). The requirements are
in [PROJECT_BRIEF.md](PROJECT_BRIEF.md).
