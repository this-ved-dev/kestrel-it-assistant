"""Set up, start, stop, reset and inspect the local stack (brief section 10, ADR 0030).

Usage::

    uv run python scripts/dev.py up [--no-sync]   # or: make up
    uv run python scripts/dev.py status           # or: make status
    uv run python scripts/dev.py down [--force]   # or: make down
    uv run python scripts/dev.py reset [--yes] [--delete-env]   # or: make reset ARGS=--yes

``up`` installs dependencies, creates ``.env`` from ``.env.example`` if it is missing and
generates the local signing key, loads the demo clock from ``config/demo.env``, seeds the
SQLite databases, syncs the policy index, then starts Phoenix, the MCP server, the
Conversation API, the worker and Streamlit, each bound to 127.0.0.1 with its pid and log
in ``.data/run/``. A process whose entry point doesn't exist yet is skipped, with a message.
``KESTREL_LLM_PROVIDER=fake KESTREL_RETRIEVAL_MODELS=fake`` runs it all with no network
(apart from ``uv sync`` and Phoenix's first ``uvx`` install, which use the package caches).

``down`` signals only processes whose pid file this script wrote, and only after checking
the pid still runs our command from this checkout. It never touches Kev (``.data/kev``,
port 8009), Docker stacks or anything else.

``reset`` lists exactly what it will delete, asks, deletes only this project's databases,
Chroma index and Phoenix data under ``.data/`` (never ``.data/kev`` or the Hugging Face
cache, and ``.env`` only with ``--delete-env``), then reseeds.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PHOENIX_PACKAGE = "arize-phoenix==22.1.0"  # CLAUDE.md, ADR 0003
PHOENIX_PORT = 6006
PHOENIX_GRPC_PORT = 4317
MCP_PORT = 8765  # kestrel.mcp_server.server.DEFAULT_PORT (ADR 0016)
API_PORT = 8766
STREAMLIT_PORT = 8501
KEV_PORT = 8009  # Kev's own server (ADR 0015): never ours to start or stop
DATABASES = ("kestrel.db", "checkpoints.db")
SQLITE_SIDECARS = ("", "-wal", "-shm", "-journal")
STOP_WAIT_S = 15.0
POLL_S = 0.5


@dataclass(frozen=True)
class Process:
    """One long-running process of the local stack."""

    name: str
    argv: tuple[str, ...]
    match: str  # part of its command line; a pid whose command lacks it isn't ours
    ports: tuple[int, ...] = ()
    url: str | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    requires: Path | None = None  # its entry point; skipped while that doesn't exist
    needs_module: str | None = None  # an importable module it needs
    external_ok: bool = False  # a foreign listener on its port is a warning, not a failure
    wait_s: float = 120.0  # how long to wait for its port (or to stay alive, without one)

    @property
    def port(self) -> int | None:
        """The port its health check waits for."""
        return self.ports[0] if self.ports else None


def data_dir(root: Path, environ: Mapping[str, str]) -> Path:
    """``KESTREL_DATA_DIR`` (relative to the project root), else ``.data/``."""
    raw = environ.get("KESTREL_DATA_DIR")
    if not raw:
        return root / ".data"
    path = Path(raw)
    return path if path.is_absolute() else root / path


def run_dir(root: Path, environ: Mapping[str, str]) -> Path:
    """Where pid and log files live."""
    return data_dir(root, environ) / "run"


def protected(root: Path, environ: Mapping[str, str]) -> tuple[Path, ...]:
    """Folders this script never deletes from: Kev's server, weights and caches."""
    return (root / ".data" / "kev", data_dir(root, environ) / "kev")


def processes(root: Path, environ: Mapping[str, str], python: str) -> list[Process]:
    """The stack, in start order (Phoenix first, so the others find it and trace)."""
    data = data_dir(root, environ)
    src = root / "src" / "kestrel"
    return [
        Process(
            name="phoenix",
            argv=("uvx", "--from", PHOENIX_PACKAGE, "phoenix", "serve"),
            match="phoenix serve",
            ports=(PHOENIX_PORT, PHOENIX_GRPC_PORT),
            url=f"http://{HOST}:{PHOENIX_PORT}",
            env={
                "PHOENIX_WORKING_DIR": str(data / "phoenix"),
                "PHOENIX_HOST": HOST,
                "PHOENIX_PORT": str(PHOENIX_PORT),
                "PHOENIX_GRPC_PORT": str(PHOENIX_GRPC_PORT),
            },
            external_ok=True,
        ),
        Process(
            name="mcp",
            argv=(python, "-m", "kestrel.mcp_server", "--port", str(MCP_PORT)),
            match="kestrel.mcp_server",
            ports=(MCP_PORT,),
            url=f"http://{HOST}:{MCP_PORT}/mcp",
        ),
        Process(
            name="api",
            argv=(python, "-m", "kestrel.api", "--host", HOST, "--port", str(API_PORT)),
            match="kestrel.api",
            ports=(API_PORT,),
            url=f"http://{HOST}:{API_PORT}",
            requires=src / "api" / "__main__.py",
        ),
        Process(
            name="worker",
            argv=(python, "-m", "kestrel.worker"),
            match="kestrel.worker",
            requires=src / "worker" / "__main__.py",
            wait_s=3.0,
        ),
        Process(
            name="streamlit",
            argv=(
                python,
                "-m",
                "streamlit",
                "run",
                str(root / "app" / "streamlit_app.py"),
                "--server.address",
                HOST,
                "--server.port",
                str(STREAMLIT_PORT),
                "--server.headless",
                "true",
                "--browser.gatherUsageStats",
                "false",
            ),
            match="streamlit run",
            ports=(STREAMLIT_PORT,),
            url=f"http://{HOST}:{STREAMLIT_PORT}",
            requires=root / "app" / "streamlit_app.py",
            needs_module="streamlit",
        ),
    ]


def _file_values(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def child_env(environ: Mapping[str, str], root: Path) -> dict[str, str]:
    """The environment every step and process gets.

    - The demo clock (``config/demo.env``, ADR 0013) fills ``KESTREL_AS_OF`` unless it is
      already set, in the shell or in ``.env``.
    - With fake retrieval models and no explicit vector store, the index stays in memory,
      so hashing vectors never land in the persistent Chroma index (it records content
      hashes, not which embedder made the vectors).

    Values from ``.env`` (credentials included) are not copied in: each process reads
    ``.env`` itself.
    """
    env = dict(environ)
    configured = {**_file_values(root / ".env"), **{k: v for k, v in environ.items() if v}}
    for name, value in _file_values(root / "config" / "demo.env").items():
        if not configured.get(name):
            env[name] = value
    if configured.get("KESTREL_RETRIEVAL_MODELS") == "fake" and not configured.get(
        "KESTREL_VECTOR_STORE"
    ):
        env["KESTREL_VECTOR_STORE"] = "memory"
    return env


def ensure_env(root: Path) -> str:
    """Create ``.env`` from the example if missing and fill a blank signing key.

    An existing ``.env`` is never replaced: only a missing or blank
    ``KESTREL_MCP_SIGNING_KEY`` line is written (``kestrel.keys``), every other line kept.
    """
    from kestrel.keys import KEY_VARIABLE, ensure_signing_key

    path = root / ".env"
    existed = path.exists()
    generated = ensure_signing_key(path, example=root / ".env.example")
    where = ".env kept" if existed else ".env created from .env.example"
    key = "generated" if generated else "already set"
    return f"{where}; {KEY_VARIABLE} {key} (the value is not shown)"


class System:
    """Everything that touches the OS. Tests pass a fake with the same methods."""

    def run(self, argv: Sequence[str], env: Mapping[str, str], cwd: Path) -> int:
        """Run a setup step to completion; its output goes to the terminal."""
        return subprocess.run(list(argv), env=dict(env), cwd=cwd, check=False).returncode

    def spawn(self, argv: Sequence[str], env: Mapping[str, str], cwd: Path, log: Path) -> int:
        """Start a detached process in its own session, logging to ``log``."""
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as out:
            out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(argv)}\n".encode())
            out.flush()
            proc = subprocess.Popen(
                list(argv),
                cwd=cwd,
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        return proc.pid

    def command_of(self, pid: int) -> str | None:
        """The pid's command line, or None if no such process."""
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False
        )
        command = result.stdout.strip()
        return command if result.returncode == 0 and command else None

    def cwd_of(self, pid: int) -> Path | None:
        """The pid's working directory, or None if it can't be read."""
        proc = Path(f"/proc/{pid}/cwd")
        if proc.exists():
            try:
                return proc.resolve()
            except OSError:
                return None
        if shutil.which("lsof") is None:
            return None
        result = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in result.stdout.splitlines():
            if line.startswith("n"):
                return Path(line[1:]).resolve()
        return None

    def terminate(self, pid: int, sig: int) -> None:
        """Signal the pid's process group if it leads one (ours do), else the pid."""
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
        except ProcessLookupError:
            pass

    def port_open(self, port: int) -> bool:
        """True if something accepts connections on 127.0.0.1:port."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            return sock.connect_ex((HOST, port)) == 0

    def listeners(self, port: int) -> list[str]:
        """The addresses listening on ``port`` (``127.0.0.1:6006``, ``*:6006``...)."""
        if shutil.which("lsof") is None:
            return []
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fn"],
            capture_output=True,
            text=True,
            check=False,
        )
        return sorted({line[1:] for line in result.stdout.splitlines() if line.startswith("n")})

    def sleep(self, seconds: float) -> None:
        """Wait."""
        time.sleep(seconds)

    def ask(self, prompt: str) -> str:
        """Ask on the terminal; no terminal means no."""
        if not sys.stdin.isatty():
            return ""
        return input(prompt)

    def module_available(self, name: str) -> bool:
        """True if ``name`` can be imported here."""
        return importlib.util.find_spec(name) is not None

    def seed(self, env: Mapping[str, str], root: Path) -> str:
        """Create and seed the SQLite databases through the composition root.

        The container is built with the fake model and an in-memory, fake-embedding index:
        seeding needs neither, and the real index is synced by ``scripts/reindex.py``.
        """
        from kestrel.config import Settings
        from kestrel.factory import build_container

        quick = {
            **_file_values(root / ".env"),
            **env,
            "KESTREL_LLM_PROVIDER": "fake",
            "KESTREL_VECTOR_STORE": "memory",
            "KESTREL_RETRIEVAL_MODELS": "fake",
        }
        settings = Settings.from_env(quick, root)
        if settings.records != "sqlite":
            return "records are in memory: each process seeds its own"
        with build_container(settings, environ={}):
            pass  # the first start creates the schema and seeds an empty database
        return f"databases ready: {settings.database_path}"


@dataclass
class Stack:
    """The project root, the environment and the OS this run works with."""

    root: Path
    environ: Mapping[str, str]
    system: System
    python: str = sys.executable
    out: Callable[[str], None] = print

    def processes(self) -> list[Process]:
        """The process table for this root."""
        return processes(self.root, self.environ, self.python)

    def pid_file(self, p: Process) -> Path:
        """Where ``p``'s pid is recorded."""
        return run_dir(self.root, self.environ) / f"{p.name}.pid"

    def log_file(self, p: Process) -> Path:
        """Where ``p`` logs."""
        return run_dir(self.root, self.environ) / f"{p.name}.log"

    def recorded_pid(self, p: Process) -> int | None:
        """The pid from ``p``'s pid file, if there is a readable one."""
        try:
            return int(json.loads(self.pid_file(p).read_text(encoding="utf-8"))["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def owns(self, p: Process, pid: int) -> bool:
        """True only if ``pid`` runs ``p``'s command from this project root."""
        command = self.system.command_of(pid)
        if command is None or p.match not in command:
            return False
        cwd = self.system.cwd_of(pid)
        return cwd is not None and cwd.resolve() == self.root.resolve()

    def state(self, p: Process) -> tuple[str, int | None]:
        """``running``, ``stale`` (pid file, process gone), ``foreign`` or ``stopped``."""
        pid = self.recorded_pid(p)
        if pid is not None and self.owns(p, pid):
            return "running", pid
        if any(self.system.port_open(port) for port in p.ports):
            return "foreign", pid
        return ("stale", pid) if pid is not None else ("stopped", None)


# --- up -------------------------------------------------------------------------------


def prepare(stack: Stack, *, sync: bool) -> dict[str, str] | None:
    """Install, ``.env`` and keys, demo clock, seed and reindex. None if a step failed."""
    out, system, root = stack.out, stack.system, stack.root
    if sync:
        out("uv sync")
        if system.run(("uv", "sync"), stack.environ, root) != 0:
            out("uv sync failed")
            return None
    out(ensure_env(root))
    env = child_env(stack.environ, root)
    as_of = env.get("KESTREL_AS_OF") or "unset (system clock)"
    provider = env.get("KESTREL_LLM_PROVIDER") or "foundry"
    retrieval = env.get("KESTREL_RETRIEVAL_MODELS") or "local"
    out(f"clock: KESTREL_AS_OF={as_of}; model: {provider}; retrieval models: {retrieval}")
    try:
        out(system.seed(env, root))
    except Exception as exc:  # noqa: BLE001 - reported, and up stops here
        out(f"seeding failed: {type(exc).__name__}: {exc}")
        return None
    out("reindex")
    if system.run((stack.python, str(root / "scripts" / "reindex.py")), env, root) != 0:
        out("reindex failed")
        return None
    return env


def _start(stack: Stack, p: Process, env: Mapping[str, str]) -> bool:
    """Start ``p`` unless it runs already. False if it should be running and isn't."""
    out, system = stack.out, stack.system
    if p.requires is not None and not p.requires.exists():
        out(f"{p.name}: skipped, {_shown(stack.root, p.requires)} doesn't exist yet")
        return True
    if p.needs_module is not None and not system.module_available(p.needs_module):
        out(f"{p.name}: skipped, the {p.needs_module} package isn't installed")
        return True
    state, pid = stack.state(p)
    if state == "running":
        out(f"{p.name}: already running (pid {pid})")
        return True
    if state == "stale" or (state == "foreign" and pid is not None):
        stack.pid_file(p).unlink(missing_ok=True)
    busy = [port for port in p.ports if system.port_open(port)]
    if busy:
        ports = ", ".join(str(port) for port in busy)
        if p.external_ok:
            out(
                f"{p.name}: port {ports} in use by a process this script didn't start; "
                "leaving it alone (if it is Phoenix, traces go to it)"
            )
            return True
        out(f"{p.name}: port {ports} in use by a process this script didn't start; not started")
        return False
    log = stack.log_file(p)
    log.parent.mkdir(parents=True, exist_ok=True)
    pid = system.spawn(p.argv, {**env, **p.env}, stack.root, log)
    stack.pid_file(p).write_text(
        json.dumps({"pid": pid, "argv": list(p.argv), "started": time.time()}), encoding="utf-8"
    )
    if not _wait_ready(stack, p, pid):
        out(f"{p.name}: did not come up; see {log}")
        return False
    wide = [
        addr
        for port in p.ports
        for addr in system.listeners(port)
        if not addr.startswith((f"{HOST}:", "[::1]:"))
    ]
    if wide:
        out(f"{p.name}: listening on {', '.join(wide)}, not only {HOST}; stop it with `make down`")
        return False
    out(f"{p.name}: started (pid {pid}), log {log}")
    return True


def _shown(root: Path, path: Path) -> Path:
    return path.relative_to(root) if path.is_relative_to(root) else path


def _wait_ready(stack: Stack, p: Process, pid: int) -> bool:
    waited = 0.0
    while True:
        alive = stack.owns(p, pid)
        if p.port is not None and alive and stack.system.port_open(p.port):
            return True
        if not alive:
            return False
        if waited >= p.wait_s:
            return p.port is None  # a process without a port is ready if it stays up
        stack.system.sleep(POLL_S)
        waited += POLL_S


def up(stack: Stack, *, sync: bool = True) -> int:
    """Prepare everything, start what isn't running, print the URLs."""
    env = prepare(stack, sync=sync)
    if env is None:
        return 1
    ok = all([_start(stack, p, env) for p in stack.processes()])
    stack.out("")
    for p in stack.processes():
        if p.url and stack.state(p)[0] in {"running", "foreign"}:
            stack.out(f"  {p.name:<10} {p.url}")
    stack.out("stop with `make down`; status with `make status`")
    return 0 if ok else 1


# --- down -----------------------------------------------------------------------------


def down(stack: Stack, *, force: bool = False) -> int:
    """Stop what ``up`` started, newest first. Nothing without our pid file is touched."""
    out, system = stack.out, stack.system
    ok = True
    recorded = [p for p in reversed(stack.processes()) if stack.pid_file(p).exists()]
    if not recorded:
        out(f"nothing to stop: no pid files in {run_dir(stack.root, stack.environ)}")
    for p in recorded:
        pid_file = stack.pid_file(p)
        pid = stack.recorded_pid(p)
        if pid is None or not stack.owns(p, pid):
            command = system.command_of(pid) if pid is not None else None
            seen = f"now runs {command!r}" if command else "has exited"
            out(f"{p.name}: pid {pid} is not ours ({seen}); signalled nothing, removed pid file")
            pid_file.unlink(missing_ok=True)
            continue
        system.terminate(pid, signal.SIGTERM)
        if _wait_gone(stack, p, pid) or (force and _kill(stack, p, pid)):
            pid_file.unlink(missing_ok=True)
            out(f"{p.name}: stopped (pid {pid})")
        else:
            out(f"{p.name}: pid {pid} still running after SIGTERM; `down --force` sends SIGKILL")
            ok = False
    return 0 if ok else 1


def _wait_gone(stack: Stack, p: Process, pid: int) -> bool:
    waited = 0.0
    while stack.owns(p, pid):
        if waited >= STOP_WAIT_S:
            return False
        stack.system.sleep(POLL_S)
        waited += POLL_S
    return True


def _kill(stack: Stack, p: Process, pid: int) -> bool:
    stack.system.terminate(pid, signal.SIGKILL)
    return _wait_gone(stack, p, pid)


# --- reset ----------------------------------------------------------------------------


def reset_plan(
    root: Path,
    environ: Mapping[str, str],
    *,
    delete_env: bool = False,
    keep_phoenix: bool = False,
) -> list[Path]:
    """Exactly what ``reset`` deletes: databases, Chroma index, Phoenix data (and ``.env``).

    A path that is, or resolves into, a protected folder (Kev) is never included.
    """
    data = data_dir(root, environ)
    candidates = [data / f"{db}{suffix}" for db in DATABASES for suffix in SQLITE_SIDECARS]
    candidates.append(data / "chroma")
    if not keep_phoenix:
        candidates.append(data / "phoenix")
    if delete_env:
        candidates.append(root / ".env")
    guarded = [g.resolve() for g in protected(root, environ)]

    def safe(path: Path) -> bool:
        real = path.resolve()
        return not any(real == g or real.is_relative_to(g) for g in guarded)

    return [p for p in candidates if (p.exists() or p.is_symlink()) and safe(p)]


def reset(stack: Stack, *, yes: bool, delete_env: bool = False, sync: bool = False) -> int:
    """List the plan, confirm, delete it, reseed."""
    out, system = stack.out, stack.system
    running = [p.name for p in stack.processes() if stack.state(p)[0] == "running"]
    if running:
        out(f"still running: {', '.join(running)}. Stop them first: make down")
        return 1
    keep_phoenix = system.port_open(PHOENIX_PORT)
    plan = reset_plan(stack.root, stack.environ, delete_env=delete_env, keep_phoenix=keep_phoenix)
    data = data_dir(stack.root, stack.environ)
    out("reset will delete:")
    for path in plan or []:
        kind = "folder" if path.is_dir() and not path.is_symlink() else "file"
        out(f"  {path} ({kind})")
    if not plan:
        out("  nothing (no project data yet)")
    kept = sorted(
        str(child) for child in (data.iterdir() if data.exists() else []) if child not in plan
    )
    out("reset keeps: " + (", ".join(kept) if kept else "nothing else under " + str(data)))
    if keep_phoenix:
        out(f"  (Phoenix data kept: something listens on {PHOENIX_PORT}; stop it to reset it)")
    if not delete_env:
        out("  (.env kept; --delete-env deletes it too)")
    if plan and not yes:
        answer = system.ask("delete these? type 'yes' to continue: ")
        if answer.strip().lower() != "yes":
            out("reset cancelled; nothing deleted")
            return 1
    for path in plan:
        if path.is_symlink() or not path.is_dir():
            path.unlink(missing_ok=True)
        else:
            shutil.rmtree(path)
    out(f"deleted {len(plan)} path(s); reseeding")
    return 0 if prepare(stack, sync=sync) is not None else 1


# --- status ---------------------------------------------------------------------------


def status(stack: Stack) -> int:
    """One line per process: state, port, URL, log."""
    for p in stack.processes():
        state, pid = stack.state(p)
        if p.requires is not None and not p.requires.exists():
            label = "not available (no entry point yet)"
        elif state == "running":
            label = f"running (pid {pid})"
        elif state == "foreign":
            label = "port in use, not ours"
        else:
            label = "stopped"
        port = str(p.port) if p.port else "-"
        stack.out(f"{p.name:<10} {label:<36} {port:<6} {p.url or '-'}")
    stack.out(f"pids and logs: {run_dir(stack.root, stack.environ)}")
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    system: System | None = None,
    root: Path = ROOT,
) -> int:
    """Parse the subcommand and run it."""
    parser = argparse.ArgumentParser(prog="scripts/dev.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    up_p = sub.add_parser("up", help="set up and start everything, then print the URLs")
    up_p.add_argument("--no-sync", action="store_true", help="skip `uv sync`")
    down_p = sub.add_parser("down", help="stop what `up` started")
    down_p.add_argument("--force", action="store_true", help="SIGKILL what ignores SIGTERM")
    reset_p = sub.add_parser("reset", help="delete local project data, then reseed")
    reset_p.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    reset_p.add_argument("--delete-env", action="store_true", help="delete .env as well")
    sub.add_parser("status", help="show each process, its port and URL")
    args = parser.parse_args(argv)
    stack = Stack(
        root=root,
        environ=dict(os.environ if environ is None else environ),
        system=system or System(),
    )
    if args.command == "up":
        return up(stack, sync=not args.no_sync)
    if args.command == "down":
        return down(stack, force=args.force)
    if args.command == "reset":
        return reset(stack, yes=args.yes, delete_env=args.delete_env)
    return status(stack)


if __name__ == "__main__":
    sys.exit(main())
