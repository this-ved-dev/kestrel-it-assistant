"""``scripts/dev.py``: up, down, reset and status for the local stack (ADR 0030).

Every test drives the script through a fake ``System``: no process is started or
signalled, and no port is opened.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import signal
import socket
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_dev() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kestrel_dev", ROOT / "scripts" / "dev.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["kestrel_dev"] = module
    spec.loader.exec_module(module)
    return module


dev = load_dev()


class FakeSystem:
    """Records what the script asks of the OS; processes 'listen' on the ports they're given."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.runs: list[tuple[str, ...]] = []
        self.spawned: list[tuple[str, ...]] = []
        self.spawn_env: dict[str, Mapping[str, str]] = {}
        self.alive: dict[int, tuple[tuple[str, ...], set[int]]] = {}
        self.foreign: dict[int, str] = {}  # pid -> command of processes we didn't start
        self.foreign_ports: set[int] = set()
        self.signals: list[tuple[int, int]] = []
        self.seeded: list[Mapping[str, str]] = []
        self.answers: list[str] = []
        self.prompts: list[str] = []
        self.modules: set[str] = set()
        self.bind = "127.0.0.1"
        self._next = 1000

    def run(self, argv: Sequence[str], env: Mapping[str, str], cwd: Path) -> int:
        self.runs.append(tuple(argv))
        return 0

    def spawn(self, argv: Sequence[str], env: Mapping[str, str], cwd: Path, log: Path) -> int:
        self._next += 1
        ports = set()
        for flag in ("--port", "--server.port"):
            if flag in argv:
                ports.add(int(argv[list(argv).index(flag) + 1]))
        for name in ("PHOENIX_PORT", "PHOENIX_GRPC_PORT"):
            if name in env and "phoenix" in argv:
                ports.add(int(env[name]))
        self.alive[self._next] = (tuple(argv), ports)
        self.spawned.append(tuple(argv))
        self.spawn_env[argv[-1] if "phoenix" in argv else " ".join(argv)] = env
        return self._next

    def command_of(self, pid: int) -> str | None:
        if pid in self.alive:
            return " ".join(self.alive[pid][0])
        return self.foreign.get(pid)

    def cwd_of(self, pid: int) -> Path | None:
        return self.root if pid in self.alive else Path("/elsewhere")

    def terminate(self, pid: int, sig: int) -> None:
        self.signals.append((pid, sig))
        self.alive.pop(pid, None)

    def port_open(self, port: int) -> bool:
        return port in self.foreign_ports or any(port in p for _, p in self.alive.values())

    def listeners(self, port: int) -> list[str]:
        return [f"{self.bind}:{port}"] if self.port_open(port) else []

    def sleep(self, seconds: float) -> None:
        pass

    def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else ""

    def module_available(self, name: str) -> bool:
        return name in self.modules

    def seed(self, env: Mapping[str, str], root: Path) -> str:
        self.seeded.append(env)
        return "databases ready"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A minimal project tree: the demo profile, .env.example and the reindex script."""
    (tmp_path / "config").mkdir()
    shutil.copy(ROOT / "config" / "demo.env", tmp_path / "config" / "demo.env")
    shutil.copy(ROOT / ".env.example", tmp_path / ".env.example")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "reindex.py").write_text("", encoding="utf-8")
    return tmp_path


def stack(root: Path, system: FakeSystem, environ: Mapping[str, str] | None = None):  # type: ignore[no-untyped-def]
    lines: list[str] = []
    s = dev.Stack(
        root=root,
        environ=dict(environ or {"KESTREL_LLM_PROVIDER": "fake"}),
        system=system,
        python="python",
        out=lines.append,
    )
    return s, lines


def with_entry_points(root: Path) -> None:
    for rel in ("src/kestrel/api/__main__.py", "src/kestrel/worker/__main__.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("", encoding="utf-8")
    (root / "app").mkdir(exist_ok=True)
    (root / "app" / "streamlit_app.py").write_text("", encoding="utf-8")


# --- reset ----------------------------------------------------------------------------


def make_data(root: Path) -> Path:
    data = root / ".data"
    for rel in ("chroma/index.bin", "phoenix/phoenix.db", "kev/checkpoints/head.pt", "eval/r.json"):
        (data / rel).parent.mkdir(parents=True, exist_ok=True)
        (data / rel).write_text("x", encoding="utf-8")
    for name in ("kestrel.db", "kestrel.db-wal", "checkpoints.db"):
        (data / name).write_text("x", encoding="utf-8")
    return data


def test_the_reset_plan_names_project_data_and_never_kev_or_env(root: Path) -> None:
    data = make_data(root)
    (root / ".env").write_text("A=1\n", encoding="utf-8")

    plan = dev.reset_plan(root, {})

    assert set(plan) == {
        data / "kestrel.db",
        data / "kestrel.db-wal",
        data / "checkpoints.db",
        data / "chroma",
        data / "phoenix",
    }
    assert all(not p.is_relative_to(data / "kev") for p in plan)
    assert root / ".env" not in plan


def test_env_is_in_the_plan_only_with_its_own_flag(root: Path) -> None:
    make_data(root)
    (root / ".env").write_text("A=1\n", encoding="utf-8")

    assert root / ".env" in dev.reset_plan(root, {}, delete_env=True)


def test_kev_is_never_in_the_plan_even_through_a_symlink(root: Path) -> None:
    data = make_data(root)
    shutil.rmtree(data / "chroma")
    (data / "chroma").symlink_to(data / "kev", target_is_directory=True)

    plan = dev.reset_plan(root, {})

    assert data / "chroma" not in plan
    assert (data / "kev" / "checkpoints" / "head.pt").exists()


def test_reset_lists_every_path_first_and_deletes_nothing_without_a_yes(root: Path) -> None:
    data = make_data(root)
    system = FakeSystem(root)
    system.answers = ["n"]
    s, lines = stack(root, system)

    status = dev.reset(s, yes=False)

    assert status == 1
    listed = "\n".join(lines)
    for path in ("kestrel.db", "checkpoints.db", "chroma", "phoenix"):
        assert path in listed
    assert "kev" not in listed.split("will delete")[1].split("keeps")[0]
    assert system.prompts, "it asks before deleting"
    assert (data / "kestrel.db").exists() and (data / "chroma").exists()
    assert not system.seeded


def test_reset_with_yes_deletes_the_plan_keeps_kev_and_reseeds(root: Path) -> None:
    data = make_data(root)
    system = FakeSystem(root)
    s, lines = stack(root, system)

    status = dev.reset(s, yes=True)

    assert status == 0
    assert not (data / "kestrel.db").exists()
    assert not (data / "chroma").exists()
    assert (data / "kev" / "checkpoints" / "head.pt").exists()
    assert (data / "eval" / "r.json").exists()
    assert not system.prompts
    assert len(system.seeded) == 1
    assert ("python", str(root / "scripts" / "reindex.py")) in system.runs
    assert any("will delete" in line for line in lines)


def test_reset_refuses_while_our_processes_run(root: Path) -> None:
    data = make_data(root)
    system = FakeSystem(root)
    s, _ = stack(root, system)
    dev.up(s, sync=False)

    status = dev.reset(s, yes=True)

    assert status == 1
    assert (data / "kestrel.db").exists()


def test_reset_keeps_phoenix_data_while_something_listens_on_its_port(root: Path) -> None:
    data = make_data(root)
    system = FakeSystem(root)
    system.foreign_ports = {6006}
    s, _ = stack(root, system)

    dev.reset(s, yes=True)

    assert (data / "phoenix" / "phoenix.db").exists()
    assert not (data / "kestrel.db").exists()


# --- down -----------------------------------------------------------------------------


def write_pid(root: Path, name: str, pid: int) -> Path:
    run = root / ".data" / "run"
    run.mkdir(parents=True, exist_ok=True)
    path = run / f"{name}.pid"
    path.write_text(f'{{"pid": {pid}}}', encoding="utf-8")
    return path


def test_down_does_not_signal_a_pid_that_is_no_longer_ours(root: Path) -> None:
    system = FakeSystem(root)
    system.foreign = {4242: "/usr/bin/python -m something.else"}
    pid_file = write_pid(root, "mcp", 4242)
    s, lines = stack(root, system)

    dev.down(s)

    assert system.signals == []
    assert not pid_file.exists(), "the stale pid file is ours to remove"
    assert any("4242" in line and "not ours" in line for line in lines)


def test_down_does_not_signal_a_pid_whose_command_matches_but_runs_elsewhere(root: Path) -> None:
    system = FakeSystem(root)
    system.foreign = {4343: "python -m kestrel.mcp_server --port 8765"}  # another checkout
    write_pid(root, "mcp", 4343)
    s, _ = stack(root, system)

    dev.down(s)

    assert system.signals == []


def test_down_never_reads_pid_files_it_did_not_write(root: Path) -> None:
    system = FakeSystem(root)
    system.foreign = {38645: "python -m kev.serve --port 8009"}
    write_pid(root, "kev", 38645)
    s, _ = stack(root, system)

    dev.down(s)

    assert system.signals == []
    assert (root / ".data" / "run" / "kev.pid").exists()


def test_down_says_when_there_is_nothing_to_stop(root: Path) -> None:
    system = FakeSystem(root)
    system.foreign_ports = {6006, 4317}
    s, lines = stack(root, system)

    assert dev.down(s) == 0

    assert system.signals == []
    assert any("nothing to stop" in line for line in lines)


def test_down_sends_sigterm_to_what_up_started_and_removes_the_pid_files(root: Path) -> None:
    system = FakeSystem(root)
    s, _ = stack(root, system)
    dev.up(s, sync=False)
    started = set(system.alive)

    status = dev.down(s)

    assert status == 0
    assert {pid for pid, _ in system.signals} == started
    assert all(sig == signal.SIGTERM for _, sig in system.signals)
    assert not list((root / ".data" / "run").glob("*.pid"))


# --- up -------------------------------------------------------------------------------


def test_up_does_not_overwrite_an_existing_env(root: Path) -> None:
    text = "KESTREL_MCP_SIGNING_KEY=already-here\nANTHROPIC_FOUNDRY_RESOURCE=mine\n"
    (root / ".env").write_text(text, encoding="utf-8")
    s, _ = stack(root, FakeSystem(root))

    dev.up(s, sync=False)

    assert (root / ".env").read_text(encoding="utf-8") == text


def test_up_creates_env_from_the_example_with_a_signing_key(root: Path) -> None:
    s, _ = stack(root, FakeSystem(root))

    dev.up(s, sync=False)

    env = (root / ".env").read_text(encoding="utf-8")
    assert "ANTHROPIC_FOUNDRY_RESOURCE=" in env
    key = next(x for x in env.splitlines() if x.startswith("KESTREL_MCP_SIGNING_KEY="))
    assert len(key.split("=", 1)[1]) > 20


def test_up_runs_sync_seed_and_reindex_before_starting_anything(root: Path) -> None:
    system = FakeSystem(root)
    s, _ = stack(root, system)

    assert dev.up(s) == 0

    assert system.runs[0] == ("uv", "sync")
    assert ("python", str(root / "scripts" / "reindex.py")) in system.runs
    assert len(system.seeded) == 1


def test_the_demo_clock_is_loaded_for_every_step(root: Path) -> None:
    system = FakeSystem(root)
    s, lines = stack(root, system)

    dev.up(s, sync=False)

    assert system.seeded[0]["KESTREL_AS_OF"] == "2026-11-27"
    assert all(env["KESTREL_AS_OF"] == "2026-11-27" for env in system.spawn_env.values())
    assert any("2026-11-27" in line for line in lines)


def test_the_demo_clock_comes_from_config_demo_env(root: Path) -> None:
    env = dev.child_env({}, root)

    assert env["KESTREL_AS_OF"] == "2026-11-27"


def test_an_explicit_clock_wins_over_the_demo_profile(root: Path) -> None:
    assert dev.child_env({"KESTREL_AS_OF": "2026-12-01"}, root)["KESTREL_AS_OF"] == "2026-12-01"


def test_a_clock_set_in_env_file_wins_over_the_demo_profile(root: Path) -> None:
    (root / ".env").write_text("KESTREL_AS_OF=2026-12-02\n", encoding="utf-8")

    assert "KESTREL_AS_OF" not in dev.child_env({}, root)  # the process reads .env itself


def test_offline_fake_retrieval_keeps_hashing_vectors_out_of_the_persistent_index(
    root: Path,
) -> None:
    env = dev.child_env({"KESTREL_RETRIEVAL_MODELS": "fake"}, root)

    assert env["KESTREL_VECTOR_STORE"] == "memory"
    explicit = {"KESTREL_RETRIEVAL_MODELS": "fake", "KESTREL_VECTOR_STORE": "chroma"}
    assert dev.child_env(explicit, root)["KESTREL_VECTOR_STORE"] == "chroma"


def test_the_fake_provider_reaches_every_process(root: Path) -> None:
    system = FakeSystem(root)
    s, _ = stack(root, system, {"KESTREL_LLM_PROVIDER": "fake"})

    dev.up(s, sync=False)

    assert system.spawn_env
    assert all(env["KESTREL_LLM_PROVIDER"] == "fake" for env in system.spawn_env.values())


def test_up_twice_starts_nothing_new(root: Path) -> None:
    system = FakeSystem(root)
    with_entry_points(root)
    system.modules = {"streamlit"}
    s, lines = stack(root, system)

    assert dev.up(s, sync=False) == 0
    first = list(system.spawned)
    assert dev.up(s, sync=False) == 0

    assert system.spawned == first
    assert len(first) == 5
    assert sum("already running" in line for line in lines) == 5


def test_up_starts_phoenix_with_the_pinned_command_and_its_data_under_dot_data(
    root: Path,
) -> None:
    system = FakeSystem(root)
    s, _ = stack(root, system)

    dev.up(s, sync=False)

    phoenix = system.spawned[0]
    assert phoenix == ("uvx", "--from", "arize-phoenix==22.1.0", "phoenix", "serve")
    env = system.spawn_env["serve"]
    assert env["PHOENIX_WORKING_DIR"] == str(root / ".data" / "phoenix")
    assert (env["PHOENIX_PORT"], env["PHOENIX_GRPC_PORT"]) == ("6006", "4317")


def test_up_leaves_a_port_held_by_another_process_alone(root: Path) -> None:
    system = FakeSystem(root)
    system.foreign_ports = {6006, 4317}
    s, lines = stack(root, system)

    dev.up(s, sync=False)

    assert not any("phoenix" in argv for argv in system.spawned)
    assert any("phoenix" in line and "in use" in line for line in lines)


def test_up_fails_when_the_mcp_port_is_taken(root: Path) -> None:
    system = FakeSystem(root)
    system.foreign_ports = {8765}
    s, _ = stack(root, system)

    assert dev.up(s, sync=False) == 1
    assert not any("kestrel.mcp_server" in argv for argv in system.spawned)


def test_up_skips_what_does_not_exist_yet_and_says_so(root: Path) -> None:
    system = FakeSystem(root)
    s, lines = stack(root, system)

    assert dev.up(s, sync=False) == 0

    started = {" ".join(argv) for argv in system.spawned}
    assert not any("kestrel.api" in a or "kestrel.worker" in a for a in started)
    assert not any("streamlit" in a for a in started)
    for name in ("api", "worker", "streamlit"):
        assert any(line.startswith(f"{name}:") and "skipped" in line for line in lines)


def test_up_fails_if_a_process_listens_beyond_loopback(root: Path) -> None:
    system = FakeSystem(root)
    system.bind = "*"
    s, lines = stack(root, system)

    assert dev.up(s, sync=False) == 1
    assert any("127.0.0.1" in line and "*:" in line for line in lines)


def test_up_prints_the_urls(root: Path) -> None:
    system = FakeSystem(root)
    s, lines = stack(root, system)

    dev.up(s, sync=False)

    text = "\n".join(lines)
    assert "http://127.0.0.1:6006" in text
    assert "http://127.0.0.1:8765/mcp" in text


# --- the process table ----------------------------------------------------------------


def test_every_process_binds_to_loopback_and_none_is_kev(root: Path) -> None:
    from kestrel.mcp_server.server import HOST

    def after(argv: Sequence[str], flag: str) -> str:
        return argv[list(argv).index(flag) + 1]

    table = {p.name: p for p in dev.processes(root, {}, "python")}

    assert set(table) == {"phoenix", "mcp", "api", "worker", "streamlit"}
    assert table["phoenix"].env["PHOENIX_HOST"] == "127.0.0.1"
    assert HOST == "127.0.0.1"  # the MCP server binds its own constant
    assert after(table["api"].argv, "--host") == "127.0.0.1"
    assert after(table["streamlit"].argv, "--server.address") == "127.0.0.1"
    for p in table.values():
        assert 8009 not in p.ports
        assert ".data/kev" not in " ".join(p.argv)
        if p.url:
            assert p.url.startswith("http://127.0.0.1:")


# --- status ---------------------------------------------------------------------------


def test_status_shows_each_process_its_state_port_and_url(root: Path) -> None:
    system = FakeSystem(root)
    s, lines = stack(root, system)
    dev.up(s, sync=False)
    lines.clear()

    assert dev.status(s) == 0

    text = "\n".join(lines)
    for name in ("phoenix", "mcp", "api", "worker", "streamlit"):
        assert name in text
    mcp = next(line for line in lines if line.startswith("mcp"))
    assert "running" in mcp and "8765" in mcp and "http://127.0.0.1:8765/mcp" in mcp


def test_status_marks_a_port_held_by_someone_else(root: Path) -> None:
    system = FakeSystem(root)
    system.foreign_ports = {6006}
    s, lines = stack(root, system)

    dev.status(s)

    phoenix = next(line for line in lines if line.startswith("phoenix"))
    assert "not ours" in phoenix


# --- Makefile -------------------------------------------------------------------------


@pytest.mark.parametrize("target", ["up", "down", "reset", "status"])
def test_the_makefile_targets_call_the_script(target: str) -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert f"\n{target}:" in makefile
    assert f"uv run python scripts/dev.py {target}" in makefile


# --- the real System, with a stand-in process -----------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_a_real_stand_in_starts_on_loopback_and_down_stops_it(tmp_path: Path) -> None:
    port = free_port()
    stand_in = dev.Process(
        name="standin",
        argv=(sys.executable, "-m", "http.server", "--bind", "127.0.0.1", str(port)),
        match="http.server",
        ports=(port,),
        url=f"http://127.0.0.1:{port}",
        wait_s=20.0,
    )

    class OneProcess(dev.Stack):  # type: ignore[misc, name-defined]
        def processes(self):  # type: ignore[no-untyped-def]
            return [stand_in]

    lines: list[str] = []
    s = OneProcess(root=tmp_path, environ={}, system=dev.System(), out=lines.append)
    pid = None
    try:
        assert dev._start(s, stand_in, {"PATH": os.environ.get("PATH", "")}), lines
        state, pid = s.state(stand_in)
        assert state == "running" and pid is not None
        assert all(a.startswith("127.0.0.1:") for a in s.system.listeners(port))

        assert dev.down(s) == 0, lines

        assert not s.owns(stand_in, pid)
        assert not s.system.port_open(port)
        assert not s.pid_file(stand_in).exists()
    finally:
        if pid is not None and s.owns(stand_in, pid):
            s.system.terminate(pid, signal.SIGKILL)


def test_the_real_system_knows_this_process_and_not_a_missing_one() -> None:
    system = dev.System()

    assert "python" in (system.command_of(os.getpid()) or "").lower()
    assert system.cwd_of(os.getpid()) == Path.cwd().resolve()
    assert system.command_of(99_999_999) is None
