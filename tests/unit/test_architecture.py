"""Ports and adapters (brief section 4.3, CLAUDE.md): checked on every run, not by review alone.

- The domain is pure: standard library and ``kestrel.domain`` only.
- Only the composition root (``kestrel/factory.py``) imports adapters.
- Only adapters import the heavy third-party clients.
"""

import ast
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "kestrel"
CLIENT_LIBRARIES = {"anthropic", "chromadb", "sentence_transformers", "torch"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def _modules(*parts: str) -> list[Path]:
    return sorted((SRC.joinpath(*parts)).rglob("*.py"))


@pytest.mark.parametrize("path", _modules("domain"), ids=lambda p: p.name)
def test_the_domain_imports_only_the_standard_library_and_itself(path: Path) -> None:
    outside = {
        name
        for name in _imports(path)
        if name.split(".")[0] not in sys.stdlib_module_names
        and not name.startswith("kestrel.domain")
    }

    assert outside == set()


@pytest.mark.parametrize(
    "path",
    [p for p in _modules() if "adapters" not in p.parts and p.name != "factory.py"],
    ids=lambda p: str(p.relative_to(SRC)),
)
def test_only_the_composition_root_imports_adapters(path: Path) -> None:
    assert not {n for n in _imports(path) if n.startswith("kestrel.adapters")}


@pytest.mark.parametrize(
    "path",
    [p for p in _modules() if "adapters" not in p.parts],
    ids=lambda p: str(p.relative_to(SRC)),
)
def test_model_and_vector_clients_stay_inside_adapters(path: Path) -> None:
    assert not {n for n in _imports(path) if n.split(".")[0] in CLIENT_LIBRARIES}
