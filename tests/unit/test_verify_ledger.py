"""scripts/verify_ledger.py: passes on a clean ledger and fails on a tampered row."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

from kestrel.adapters.sqlite.ledger import SqliteDecisionLedger
from tests.contract.test_decision_ledger import draft

ROOT = Path(__file__).resolve().parents[2]


def _load_main():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "verify_ledger", ROOT / "scripts" / "verify_ledger.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_ledger"] = module
    spec.loader.exec_module(module)
    return module.main


main = _load_main()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "kestrel.db"
    ledger = SqliteDecisionLedger(path)
    for n in range(1, 4):
        ledger.append(draft(f"REQ-00000{n}"))
    return path


def test_a_clean_ledger_passes(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", str(db)]) == 0
    assert "3 entries" in capsys.readouterr().out


def test_the_database_refuses_edits(db: Path) -> None:
    with sqlite3.connect(db) as conn, pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE decision_ledger SET final = 'approve' WHERE seq = 2")
    with sqlite3.connect(db) as conn, pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM decision_ledger WHERE seq = 2")


def test_a_tampered_row_fails(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Someone with file access drops the guard and edits a decision: verification catches it."""
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TRIGGER decision_ledger_no_update")
        conn.execute("UPDATE decision_ledger SET final = 'approve' WHERE seq = 2")

    assert main(["--db", str(db)]) == 1
    out = capsys.readouterr().out
    assert "seq 2" in out and "hash_mismatch" in out


def test_a_missing_database(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", str(tmp_path / "none.db")]) == 2
    assert "no database" in capsys.readouterr().err
