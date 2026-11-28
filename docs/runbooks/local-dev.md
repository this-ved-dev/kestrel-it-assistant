# Runbook: run the local stack (`make up`, `down`, `reset`, `status`)

`scripts/dev.py` sets up and runs everything on this machine (brief section 10, ADR 0030).
The `Makefile` targets call it, so `make up` and `uv run python scripts/dev.py up` are the
same thing. Every process listens on 127.0.0.1 only, and all state lives under `.data/`
(gitignored).

| Process | Command it runs | Port | URL |
|---|---|---|---|
| `phoenix` | `uvx --from arize-phoenix==22.1.0 phoenix serve`, data in `.data/phoenix/` | 6006 (UI, OTLP/HTTP), 4317 (gRPC) | <http://127.0.0.1:6006> |
| `mcp` | `python -m kestrel.mcp_server --port 8765` | 8765 | <http://127.0.0.1:8765/mcp> |
| `api` | `python -m kestrel.api --host 127.0.0.1 --port 8766` | 8766 | <http://127.0.0.1:8766> |
| `worker` | `python -m kestrel.worker` | none | none |
| `streamlit` | `python -m streamlit run app/streamlit_app.py --server.address 127.0.0.1 --server.port 8501 --server.headless true` | 8501 | <http://127.0.0.1:8501> |

A process whose entry point doesn't exist yet is skipped with a message, not an error.
Today that is only Streamlit (`app/streamlit_app.py`, or the `streamlit` package).

What each of our processes needs:

- **`mcp`** calls no model. It builds its container without one, so it starts with any
  `KESTREL_LLM_PROVIDER` and never reads or holds the Foundry key.
- **`api`** and **`worker`** call models. With the default `KESTREL_LLM_PROVIDER=foundry`
  they need `ANTHROPIC_FOUNDRY_API_KEY` and `ANTHROPIC_FOUNDRY_RESOURCE` in `.env`. Both
  build their service through `factory.build_service`. Their tools call the MCP server at
  `--mcp-url`, which defaults to `http://127.0.0.1:8765/mcp`. Each refuses an MCP URL
  that isn't on 127.0.0.1, because every tool call carries a token signed in that process.
  The API's `--host` accepts only `127.0.0.1`.
- **All three** trace to Phoenix (project `kestrel-<KESTREL_ENV>`) if it answers at
  startup. Otherwise they start anyway and log `warning: Phoenix is not reachable`.

They share records only with `KESTREL_RECORDS=sqlite`, the default. With memory records,
each process has its own records and queue, and the API and the worker log a warning.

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
3. Loads the demo clock from `config/demo.env` (`KESTREL_AS_OF=2026-11-27`, ADR 0013).
   A value already set in the shell or in `.env` wins. The line `clock: ...` shows the
   value in use.
4. Seeds `.data/kestrel.db` on first start, through `factory.build_container`.
5. Syncs the policy index (`scripts/reindex.py`).
6. Starts each process that isn't already running, and waits for its port (up to 120
   seconds; the worker has 3 seconds to stay up).
7. Prints the URLs.

Running `up` again starts nothing new: each running process shows `already running`.

With `KESTREL_RETRIEVAL_MODELS=fake` and no `KESTREL_VECTOR_STORE`, the index is kept in
memory (`KESTREL_VECTOR_STORE=memory`). The persistent Chroma index stores content hashes,
not the embedder, so hashing vectors written there would survive a later run with the real
models.

## Status

```bash
make status
```

Each process shows one of these states:

- `running (pid N)`
- `stopped`
- `port in use, not ours`: something this script didn't start is listening there.
- `not available (no entry point yet)`

## Stop

```bash
make down                 # SIGTERM, then waits up to 15 s for each process
make down ARGS=--force    # also SIGKILL whatever ignored SIGTERM
```

On SIGTERM, the MCP server and the API flush their spans and exit. The worker stops
leasing, lets the job it is running finish, then exits. A decision run that takes longer
than the 15 seconds `down` waits leaves `worker: pid N still running after SIGTERM`. Run
`make down` again later, or use `--force`. The job's lease then lapses after
`queue.lease_s` (`config/app.yaml`) and a worker retries it. Handlers are idempotent
(ADR 0018), so the retry repeats no side effect.

`down` reads only the pid files it wrote (`.data/run/<name>.pid` for the five names
above). It signals a pid only if that pid still runs our command (`phoenix serve`,
`kestrel.mcp_server`, and so on) with this checkout as its working directory. Otherwise it
removes the stale pid file and signals nothing.

It never touches Kev (`.data/kev/`, port 8009; out of scope since ADR 0035), Docker stacks such as
`medrec-*`, or a Phoenix you started by hand.

## Reset

```bash
make reset                            # lists what it will delete, then asks for "yes"
make reset ARGS=--yes                 # no prompt
make reset ARGS="--yes --delete-env"  # also deletes .env (a new signing key is generated)
```

`reset` refuses while any of our processes is running, so run `make down` first. It then
prints `reset will delete:` with every path, and `reset keeps:` with everything else under
`.data/`. These are the only paths it can delete:

- `.data/kestrel.db` and `.data/checkpoints.db`, with their `-wal`, `-shm` and `-journal`
  files
- `.data/chroma/`
- `.data/phoenix/`, but not while something listens on port 6006
- `.env`, only with `--delete-env`

It never deletes `.data/kev/`, even through a symlink, or `.data/eval/`,
`.data/inspector/`, `.data/run/` or the Hugging Face cache. After deleting, it reseeds and
reindexes. The next `make up` starts from the seed state.

## Logs

Each process appends to `.data/run/<name>.log`, and every start writes a `---` header line
with the time and command.

```bash
tail -f .data/run/mcp.log
```

These logs and Phoenix hold employee text, so treat `.data/` as internal data (brief
section 11).

## Troubleshooting

- **`phoenix: port 6006, 4317 in use by a process this script didn't start`**: a Phoenix
  you started by hand (CLAUDE.md) is still running. `up` leaves it alone, and the other
  processes trace to it. To have `up` manage Phoenix, stop yours first.
- **`mcp: port 8765 in use ...; not started`**: another MCP server is running, perhaps from
  another checkout or `scripts/inspector_check.py`. Find it with
  `lsof -iTCP:8765 -sTCP:LISTEN -nP`.
- **`api: did not come up`** or **`worker: did not come up`**: check
  `.data/run/api.log` or `.data/run/worker.log`. With the default
  `KESTREL_LLM_PROVIDER=foundry` and no Foundry credentials in `.env`, each logs
  `ANTHROPIC_FOUNDRY_API_KEY, ANTHROPIC_FOUNDRY_RESOURCE not set` and exits 1. Add them to
  `.env`, or use `KESTREL_LLM_PROVIDER=fake`. The MCP server needs neither.
- **`api: port 8766 in use ...; not started`**: another API is running. Find it with
  `lsof -iTCP:8766 -sTCP:LISTEN -nP`.
- **`... listening on *:PORT, not only 127.0.0.1`**: a process bound beyond loopback.
  `up` exits 1. Run `make down` and fix the bind before you start it again.
- **`pid N is not ours`**: the process exited, and its pid now belongs to something else,
  or it runs from another checkout. Nothing was signalled, and the stale pid file was
  removed.
- **Reindex is slow on the first run**: the real embedding and reranking models load from
  the Hugging Face cache, and download once if they aren't there. Use
  `KESTREL_RETRIEVAL_MODELS=fake` to stay offline.
