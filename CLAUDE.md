# CLAUDE.md

Conventions for working on the Kestrel IT Equipment Assistant. `PROJECT_BRIEF.md` is the
requirements source; `docs/adr/` records every decision since. Keep this file current.

## Working agreements with the owner

- Say only what you verified (ran it, read it in code, or read current docs this session).
  Mark everything else **unverified**. If a check fails or is skipped, say so.
- Stop at the end of every milestone with a summary: what's done, test results, cost so
  far, open questions. Wait for approval.
- **Ask first** before:
  - creating any cloud resource, or calling any cloud service other than model calls to
    the existing Foundry deployment
  - deploying a model (the owner provisions models; Haiku 5.5 is pending)
  - deleting or overwriting anything outside files this project created, including git
    history and other local Docker stacks (such as `medrec-*`)
  - creating a remote or making a first push
  - any evaluation run expected to cost more than $10 in tokens
- **Never:**
  - commit secrets or `.env`
  - disable a failing test to get green
  - let the LLM hold credentials or choose whose data to read
  - build a custom dashboard or trace viewer (Phoenix is the viewer)

## Git

- Trunk-based, with short-lived branches: `feat/…`, `fix/…`, `chore/…`, `docs/…`.
  Conventional Commits, small commits.
- TDD is visible in history: a `test: … (red)` commit, then `feat: … (green)`.
- No branch protection (ADR 0005). Every change goes through a PR; merge your own PR only
  when CI is green, with a **rebase merge** (never squash).
- End commit messages with the `Co-Authored-By` and `Claude-Session` lines the harness
  provides.

## Commands

```bash
uv sync                                          # install (Python 3.12, locked deps)
uv run pytest -m "not integration and not foundry"   # what CI runs; no network, no Phoenix
uv run pytest -m integration                     # real embedding/rerank models (downloads once)
uv run pre-commit run --all-files                # ruff, mypy, gitleaks, yamllint, markdownlint
uv run python scripts/foundry_smoke.py           # paid (~$0.01): Foundry call + caching check
```

Phoenix (local trace viewer, ADR 0003); `make up` will wrap this in M6:

```bash
PHOENIX_WORKING_DIR=$PWD/.data/phoenix PHOENIX_HOST=127.0.0.1 PHOENIX_PORT=6006 \
PHOENIX_GRPC_PORT=4317 uvx --from arize-phoenix==22.1.0 phoenix serve
```

UI: <http://127.0.0.1:6006> (OTLP/HTTP on the same port, gRPC on 4317; ADR 0006).

## Models

`config/models.yaml` maps roles to models (ADR 0007). Never hard-code a deployment name.

- **Sonnet 5.5** (`claude-sonnet-5-5`): conversation, decider, critic, explainer.
- **Haiku 5.5**: router and extractor. It's a **placeholder** (`provisioned: false`) until
  the owner provisions it on Foundry. Until then those roles fall back to Sonnet, and the
  spans mark the fallback.
- To enable Haiku, set `provisioned: true`, then run the paid smoke and caching check once,
  with the owner's OK.

## Test markers

- No marker: runs in CI. Uses the fake model, recorded responses and `InMemorySpanExporter`.
  Tests never need Phoenix running.
- `integration`: loads real Hugging Face models. Runs in CI from the model cache, and never
  calls Foundry.
- `foundry`: calls the real deployment and costs money. Never runs in CI. Run it only on
  purpose, and state the cost first.

## Code conventions

- `src/kestrel/domain/` is pure Python with no I/O and no third-party imports. mypy runs in
  strict mode there. Coverage must be ≥90% on the domain, the router rules and the policy
  gate.
- Ports and adapters: the domain never imports adapters, and `factory.py` is the only
  composition root.
- The Foundry key is read only where the model client is built. It never goes into
  settings, prompts or spans.
- Sonnet 5.5 request rules (see `adapters/foundry/claude.py`):
  - set `output_config.effort` explicitly
  - send no `thinking`, `temperature` or `top_p`
  - no assistant prefill
  - no forced `tool_choice`: use `auto` with `strict` tools, or structured outputs
  - read only `text` blocks from the response
- Prompt caching (ADR 0004): order every prompt from stable to volatile (tools → system →
  policy context for the visibility class → request context → loop turns). Nothing volatile
  goes before breakpoint 2.
- Spans: OpenInference attributes. Wrap work in `correlate(...)` so every span carries the
  correlation IDs. Content from sensitive requests is redacted at source.
- All local data lives under `.data/` (gitignored).
