"""Chroma runs in-process only, so its unfixed HTTP-server advisories can't apply (ADR 0007).

CI's dependency scan ignores four chromadb advisories (CVE-2026-45829, -45830, -45831,
-45833). All four are in Chroma's HTTP server: its REST endpoints, tenant authorization
and RBAC provider. The ignores are only safe while nothing here starts or talks to that
server, and while we're on the version they were assessed for.
"""

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from kestrel.adapters.chroma import vector_store

ROOT = Path(__file__).resolve().parents[2]
ASSESSED_VERSION = "1.5.9"
IGNORED = ("PYSEC-2026-311", "PYSEC-2026-3813", "PYSEC-2026-3814", "PYSEC-2026-3815")
SERVER_USE = re.compile(
    r"HttpClient|AsyncHttpClient|CloudClient|chromadb\.server|chromadb\.app|chroma run"
    r"|chroma_server_|FastAPI\(.*chroma"
)
SOURCES = ("src", "scripts", "app")


def _files() -> list[Path]:
    found = [p for d in SOURCES if (ROOT / d).is_dir() for p in (ROOT / d).rglob("*.py")]
    found += [p for p in (ROOT / "Makefile", ROOT / "pyproject.toml") if p.is_file()]
    found += list((ROOT / ".github" / "workflows").glob("*.yml"))
    return found


def test_nothing_starts_or_connects_to_a_chroma_server() -> None:
    found = {
        str(path.relative_to(ROOT)): match[0]
        for path in _files()
        if (match := SERVER_USE.search(path.read_text(encoding="utf-8")))
    }

    assert found == {}


def test_the_ignores_were_assessed_for_the_locked_chromadb_version() -> None:
    """Upgrading chromadb fails here: re-run the audit and drop the ignores that no longer apply."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    (chroma,) = [p for p in lock["package"] if p["name"] == "chromadb"]

    assert chroma["version"] == ASSESSED_VERSION


def test_ci_ignores_exactly_the_assessed_advisories_and_the_adr_explains_each() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    adr = (ROOT / "docs/adr/0007-policy-answers-from-retrieval.md").read_text(encoding="utf-8")

    assert tuple(re.findall(r"--ignore-vuln (\S+)", ci)) == IGNORED
    assert all(vuln in adr for vuln in IGNORED)


def test_the_client_is_built_with_telemetry_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """1.5.9's telemetry is a no-op; this keeps it off if a later version sends it."""
    built: list[dict[str, Any]] = []

    def client(**kwargs: Any) -> object:
        built.append(kwargs)
        raise RuntimeError("stop before a collection is opened")

    monkeypatch.setattr(vector_store.chromadb, "PersistentClient", client)
    with pytest.raises(RuntimeError, match="stop"):
        vector_store.persistent_store(tmp_path)

    [kwargs] = built
    assert kwargs["settings"].anonymized_telemetry is False
