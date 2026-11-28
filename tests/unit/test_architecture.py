"""Ports and adapters (brief section 4.3, CLAUDE.md): checked on every run, not by review alone.

- The domain is pure: standard library and ``kestrel.domain`` only.
- Only the composition root (``kestrel/factory.py``) imports adapters.
- Only adapters import the heavy third-party clients.
- The agent reaches records only through the MCP tools (``ports.tools``), never storage.
- The frameworks the old design used (FastAPI, LangGraph, OpenTelemetry) stay out.

Each test names every file that breaks its rule.
"""

import ast
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "kestrel"
CLIENT_LIBRARIES = {"anthropic", "chromadb", "sentence_transformers", "torch"}
REMOVED_FRAMEWORKS = {"fastapi", "langgraph", "opentelemetry", "openinference"}
STORAGE = (
    "kestrel.ports.records",
    "kestrel.ports.runs",
    "kestrel.ports.ledger",
    "kestrel.mcp_server",
)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def _breaking(paths: Iterable[Path], bad: Callable[[str], bool]) -> dict[str, list[str]]:
    """Each file with an import that ``bad`` rejects, and those imports."""
    found = {str(p.relative_to(ROOT)): sorted(n for n in _imports(p) if bad(n)) for p in paths}
    return {path: names for path, names in found.items() if names}


def _outside_adapters() -> list[Path]:
    return [p for p in SRC.rglob("*.py") if "adapters" not in p.parts]


def test_the_domain_imports_only_the_standard_library_and_itself() -> None:
    def bad(name: str) -> bool:
        return name.split(".")[0] not in sys.stdlib_module_names and not name.startswith(
            "kestrel.domain"
        )

    assert _breaking((SRC / "domain").rglob("*.py"), bad) == {}


def test_only_the_composition_root_imports_adapters() -> None:
    paths = [p for p in _outside_adapters() if p.name != "factory.py"]

    assert _breaking(paths, lambda n: n.startswith("kestrel.adapters")) == {}


def test_model_and_vector_clients_stay_inside_adapters() -> None:
    assert _breaking(_outside_adapters(), lambda n: n.split(".")[0] in CLIENT_LIBRARIES) == {}


def test_the_agent_reaches_records_only_through_the_mcp_tools() -> None:
    def bad(name: str) -> bool:
        return name.startswith(STORAGE) or name.split(".")[0] == "sqlite3"

    assert _breaking((SRC / "agent").rglob("*.py"), bad) == {}


def test_the_removed_frameworks_stay_out() -> None:
    paths = [*SRC.rglob("*.py"), *(ROOT / "app").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")]

    assert _breaking(paths, lambda n: n.split(".")[0] in REMOVED_FRAMEWORKS) == {}
