# Runbook: run the stack (`make up`, `down`, `reset`, `status`, containers)

`scripts/dev.py` sets up and runs everything on this machine
([ADR 0001](../adr/0001-scope-and-architecture.md)). The `Makefile` targets call it, so
`make up` and `uv run python scripts/dev.py up` are the same thing. Both processes listen on
127.0.0.1 only, and all state lives under `.data/` (gitignored).

| Process | Command it runs | URL |
|---|---|---|
| `mcp` | `python -m kestrel.mcp_server --port 8765` | <http://127.0.0.1:8765/mcp> |
| `streamlit` | `python -m streamlit run app/streamlit_app.py --server.address 127.0.0.1 --server.port 8501` | <http://127.0.0.1:8501> |

- **`mcp`** serves the four tools. It calls no model and builds no index, so it starts
  with any `KESTREL_LLM_PROVIDER` and never reads the Foundry key.
- **`streamlit`** runs the service in process: intake, the agent and Ask policy. Live
  (`KESTREL_LLM_PROVIDER=foundry`, the default) it needs `ANTHROPIC_FOUNDRY_API_KEY` and
  `ANTHROPIC_FOUNDRY_RESOURCE` in `.env`. It calls the tools at `KESTREL_MCP_URL`
  (default `http://127.0.0.1:8765/mcp`) and refuses a URL that isn't on 127.0.0.1, because
  every call carries a token signed in that process.

## Start

```bash
make up                                                           # Foundry, real retrieval
KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake make up   # offline, free
```

In order, `up` does this:

1. Runs `uv sync`. Pass `--no-sync` to the script to skip it.
2. If `.env` is missing, creates it from `.env.example` and generates
   `KESTREL_MCP_SIGNING_KEY`. An existing `.env` is never replaced. Only a missing or blank
   key line is filled in, and the key is never printed.
3. Loads the demo clock from `config/demo.env` (`KESTREL_AS_OF=2026-11-27`,
   [ADR 0006](../adr/0006-sqlite-compare-and-set-and-the-ledger.md)). A value already set
   in the shell or in `.env` wins. The line `clock: ...` shows the values in use.
4. Checks the configuration (`python -m kestrel.check`). A broken file or a missing
   credential stops here, with one line naming it, and nothing starts.
5. Seeds `.data/kestrel.db` on first start.
6. Syncs the policy index (`scripts/reindex.py`).
7. Starts each process that isn't already running, waits up to 120 seconds for its port,
   and checks it listens on 127.0.0.1 only.
8. Prints the URLs.

Running `up` again starts nothing new: each running process shows `already running`.

With `KESTREL_RETRIEVAL_MODELS=fake` and no `KESTREL_VECTOR_STORE`, the index is kept in
memory. The persistent Chroma index records content hashes, not the embedder, so hashing
vectors written there would survive a later run with the real models.

## Status

```bash
make status
```

Each process shows `running (pid N)`, `stopped`, or `port in use, not ours` (something this
script didn't start is listening there).

## Stop

```bash
make down                 # SIGTERM, then waits up to 15 s for each process
make down ARGS=--force    # also SIGKILL whatever ignored SIGTERM
```

`down` reads only the pid files it wrote (`.data/run/<name>.pid`). It signals a pid only if
that pid still runs our command from this checkout. Otherwise it removes the stale pid file
and signals nothing. It never touches `.data/kev/`, port 8009, or Docker stacks.

A decision interrupted by `down` is left unfinished. When its deadline
(`agent.run_deadline_s`) has passed, the next review queue load escalates it, so it reaches
a reviewer.

## Reset

```bash
make reset                            # lists what it will delete, then asks for "yes"
make reset ARGS=--yes                 # no prompt
make reset ARGS="--yes --delete-env"  # also deletes .env (a new signing key is generated)
```

`reset` refuses while either process is running, so run `make down` first. It prints
`reset will delete:` with every path, and `reset keeps:` with everything else under
`.data/`. These are the only paths it can delete:

- `.data/kestrel.db` with its `-wal`, `-shm` and `-journal` files (and `checkpoints.db`
  or `traces.db`, if an older version left them)
- `.data/chroma/`
- `.env`, only with `--delete-env`

It never deletes `.data/kev/` (even through a symlink), an old `.data/phoenix/`, `.data/run/`
or the Hugging Face cache. After deleting, it reseeds and reindexes.

## Logs

Each process appends to `.data/run/<name>.log`, and every start writes a `---` header line.
The app and the MCP server log JSON lines with allow-listed fields only, so no employee free
text reaches a log. `KESTREL_LOG_LEVEL` (default `INFO`) sets the level.

```bash
tail -f .data/run/streamlit.log
```

## Containers

```bash
docker compose up --build                             # live: .env supplies the keys
KESTREL_LLM_PROVIDER=fake docker compose up --build   # offline
docker compose down                                   # keeps the data volume
docker compose down --volumes                         # deletes it: requests and ledger
```

- One image, built from `Dockerfile`: the locked dependencies without dev tools (CPU
  torch on Linux) and the two retrieval models at their pinned commits. It runs as uid
  10001 with `HF_HUB_OFFLINE=1`, so nothing downloads at run time.
- Two containers. `mcp` starts first. `app` waits for its health check, runs
  `python -m kestrel.check`, warms the index, then serves Streamlit.
- `app` shares `mcp`'s network namespace, so they talk over 127.0.0.1 as they do locally.
  Only port 8501 is published, on the host's 127.0.0.1. Port 8765 can't be reached from
  the host.
- Compose reads `.env` for interpolation only, and passes each container just the
  variables it names. The Foundry key reaches `app`, never `mcp`.
- Both containers are read-only, drop every capability and keep their data in the
  `kestrel-data` volume.

## Troubleshooting

- **`configuration check failed`**: the line above it names the file or variable. Fix it,
  or run `uv run python -m kestrel.check` to see the reason again.
- **The app shows "Kestrel isn't set up correctly"**: the same check failed inside the app.
  The reason is in `.data/run/streamlit.log` (a `not configured` line).
- **`mcp: port 8765 in use ...; not started`**: another MCP server is running, perhaps from
  another checkout. Find it with `lsof -iTCP:8765 -sTCP:LISTEN -nP`.
- **`... listening on *:PORT, not only 127.0.0.1`**: a process bound beyond loopback.
  `up` exits 1. Run `make down` and fix the bind before you start it again.
- **`pid N is not ours`**: the process exited and its pid now belongs to something else, or
  it runs from another checkout. Nothing was signalled, and the stale pid file was removed.
- **Reindex is slow on the first run**: the real embedding and reranking models load from
  the Hugging Face cache, and download once if they aren't there. Use
  `KESTREL_RETRIEVAL_MODELS=fake` to stay offline.
