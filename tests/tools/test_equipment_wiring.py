"""The four tools' process: SQLite records only, no model, no vector index."""

import subprocess
import sys
from pathlib import Path

import pytest

from kestrel import factory
from kestrel.config import Settings
from kestrel.errors import ConfigurationError

from .conftest import PRIYA

ROOT = Path(__file__).resolve().parents[2]


def settings(tmp_path: Path, **env: str) -> Settings:
    return Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **env}, ROOT)


def test_builds_the_tools_without_a_model_or_an_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the tools' process built a model or an index")

    monkeypatch.setattr(factory, "build_model_provider", refuse)
    monkeypatch.setattr(factory, "build_index", refuse)

    info = factory.build_equipment_functions(settings(tmp_path)).get_employee_info(PRIYA)

    assert info.role == "engineering"
    assert (tmp_path / "kestrel.db").exists()


def test_imports_no_model_or_vector_client(tmp_path: Path) -> None:
    script = f"""
import sys
from pathlib import Path
from kestrel import factory
from kestrel.config import Settings
s = Settings.from_env({{"KESTREL_DATA_DIR": {str(tmp_path)!r}}}, Path({str(ROOT)!r}))
factory.build_equipment_functions(s).get_employee_info("{PRIYA}")
loaded = sorted(m for m in ("anthropic", "chromadb", "torch") if m in sys.modules)
print(",".join(loaded))
"""
    run = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True
    )

    assert run.stdout.strip() == ""


def test_needs_sqlite_records(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="KESTREL_RECORDS=sqlite"):
        factory.build_equipment_functions(settings(tmp_path, KESTREL_RECORDS="memory"))
