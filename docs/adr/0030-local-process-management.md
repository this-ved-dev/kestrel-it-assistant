# 0030. Run the local stack from one stdlib script with pid files, ownership checks and an allow-listed reset

- **Status:** Accepted;
  amended by [0038](0038-lean-production-ready-core.md)
- **Date:** 2026-11-27
- **Milestone:** M6

## Context

Brief section 10 asks for one command each to set up and start everything, to stop, and to
reset to the seed state. Reset may delete only this project's data, and must show what it
will delete first. The plan puts this in `scripts/dev.py` (up, down, reset and status)
behind a `Makefile`, with runtime state in `.data/run/`.

This machine runs other things that must not be touched. On 2026-11-27,
`lsof -iTCP -sTCP:LISTEN -nP` showed:

- Kev's `kev.serve` on 127.0.0.1:8009 (ADR 0015)
- Docker stacks on 8000–8002, 8080, 8081, 5433 and 5434
- a Phoenix (`phoenix serve`) started by hand on 6006 and 4317

What I verified in code, at `d01fcc4` and again at `5870f95`:

- The MCP server has an entry point (`python -m kestrel.mcp_server`). It binds its own
  `HOST = "127.0.0.1"` and seeds an empty SQLite database on first start
  (`factory._records`).
- The Conversation API (`api.app.create_app`, wired by `factory.build_service`) and the
  worker (`worker.Worker`) have no runnable entry point. Neither has a `__main__` or a
  uvicorn call.
- `app/streamlit_app.py` doesn't exist yet, and `streamlit` isn't installed in the locked
  environment.
- `sync_index` compares content hashes only, so it doesn't record which embedder made the
  stored vectors.
- The MCP server calls `build_container(settings, environ={})`. With the default
  `KESTREL_LLM_PROVIDER=foundry`, that raises `ConfigurationError` for the missing Foundry
  credentials. I reproduced this by building the container the same way.

## Decision

- **One standard-library script, `scripts/dev.py`**, with `up`, `down`, `reset` and
  `status`. The `Makefile` targets call it through `uv run`. All OS access goes through
  one `System` class, which the tests replace with a fake.
- **Process table.** Phoenix runs with the exact `uvx --from arize-phoenix==22.1.0 phoenix
  serve` command and environment from CLAUDE.md, with `PHOENIX_WORKING_DIR=.data/phoenix`.
  The table also has `mcp` (8765), `api` (8766), `worker` (no port) and `streamlit`
  (8501). Every bind is 127.0.0.1:
  - Phoenix through `PHOENIX_HOST`
  - the MCP server through its own constant
  - the API through `--host`
  - Streamlit through `--server.address`

  After start, `lsof` checks the listening address. A listener on `*` makes `up` exit 1.
- **Skipping.** A process whose entry point is missing is skipped with a message:
  `src/kestrel/api/__main__.py`, `src/kestrel/worker/__main__.py`, or
  `app/streamlit_app.py` (or the `streamlit` package). When they land, `up` starts them
  with no change here, provided the API takes `--host` and `--port`. That interface is an
  assumption the entry point must meet. It is unverified, because the entry point doesn't
  exist.
- **Start.** Each process is detached in its own session (`start_new_session`), with
  stdout and stderr appended to `.data/run/<name>.log`, and its pid in
  `.data/run/<name>.pid`. `up` waits for each port before starting the next process, so
  Phoenix is up before the MCP server checks for it.
- **Idempotency and ownership.** A recorded pid counts as ours only if `ps` shows our
  command fragment (such as `kestrel.mcp_server`) and its working directory is this
  checkout. A running process is reported as `already running`. A port held by something
  else is left alone: for Phoenix that is a warning, and for the others `up` exits 1.
  `down` sends SIGTERM to the process group of each owned pid, and waits up to 15 seconds.
  With `--force` it then sends SIGKILL. It never reads a pid file other than the five it
  writes.
- **Setup.**
  - `.env` is created from `.env.example` only if it is missing, and `kestrel.keys` fills
    only a blank signing key.
  - `config/demo.env` sets `KESTREL_AS_OF` unless the shell or `.env` already sets it.
  - Seeding goes through `factory.build_container`, with the fake model and an in-memory
    index, so it needs no models.
  - `scripts/reindex.py` syncs the real index.
- **Offline.** `KESTREL_LLM_PROVIDER=fake` passes through to every process. With
  `KESTREL_RETRIEVAL_MODELS=fake` and no explicit `KESTREL_VECTOR_STORE`, the store is set
  to `memory`, so hashing vectors never reach the persistent Chroma index.
- **Reset.** An allow-list, not a sweep of `.data/`:
  - the two SQLite databases and their sidecar files
  - `chroma/`
  - `phoenix/`, kept while anything listens on 6006
  - `.env`, only with `--delete-env`

  Any path that resolves into `.data/kev` is dropped from the plan. The plan and the kept
  entries are printed before a `yes` prompt (`--yes` skips the prompt; a missing terminal
  means no). `reset` refuses while our processes run, then reseeds.

## Alternatives considered

- **Docker Compose:** Docker is optional (brief section 10), Phoenix is already pinned as a
  `uvx` command, and Compose would add images to maintain. It would also run next to the
  `medrec-*` stacks we must not touch.
- **honcho, supervisord or overmind:** a new dependency (or a global tool) for five
  processes. None of them checks pid ownership before signalling, and none would give us
  the reset plan.
- **`pkill -f kestrel` or killing by port in `down`:** that could hit another checkout's
  server, a worktree's tests, or Kev. Only pids we recorded and can still attribute to us
  are signalled.
- **Deleting everything under `.data/` except `kev`:** that would also delete paid
  evaluation results (`.data/eval/`) and any future folder. An allow-list fails safe.
- **Writing the API and worker entry points here:** they belong in `src/kestrel/` and the
  composition root, which other work owns. `dev.py` picks them up when they exist.

## Consequences

- `make up` today starts Phoenix and the MCP server. It skips the API, the worker and
  Streamlit until their entry points and the `streamlit` dependency land.
- With the default Foundry provider, the MCP server exits at start until it builds its
  container from the real environment. `up` reports `mcp: did not come up` and points to
  the log. Offline runs work.
- A full live `up`, `status` and `down` was not run while writing this ADR, because a
  hand-started Phoenix held 6006 and 4317. A real start-and-stop is tested with a stand-in
  process (`python -m http.server`), and the rest with the fake `System`. The full live
  run is unverified.
- Revisit this if the API's entry point takes different arguments, if a process needs a
  readiness check stronger than an open port, or if Docker becomes the default.
